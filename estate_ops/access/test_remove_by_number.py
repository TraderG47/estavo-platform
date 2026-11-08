"""REMOVE <number> / REMOVE <phone> with confirmation (YES/NO, 10-minute expiry)."""

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from estate_ops.access import household, service
from estate_ops.access.test_access_codes import AccessTestBase, send
from estate_ops.utils.estate_test_fixtures import add_occupant, make_contact, unique_phone
from estate_ops.whatsapp import commands


class RemoveBase(AccessTestBase):
	def setUp(self):
		super().setUp()
		self.ada_phone, self.bola_phone = unique_phone(), unique_phone()
		self.ada = make_contact("Ada Member", self.ada_phone)
		self.bola = make_contact("Bola Member", self.bola_phone)
		unit = frappe.get_doc("Unit", self.unit.name)
		add_occupant(unit, self.ada, self.customer, role="Household", can_generate_codes=1)
		add_occupant(unit, self.bola, self.customer, role="Staff", can_generate_codes=0)
		self.ada_mask = household.mask_phone(self.ada_phone)

	def _active(self, contact):
		return service.get_occupancy(contact.name, self.customer.name)

	def _usable_numbers(self):
		"""Show the list so REMOVE <n> has a snapshot to refer to."""
		return send(self.primary, self.customer, "USERS")


class TestRemoveByNumber(RemoveBase):
	def test_users_footer_explains_remove_by_number(self):
		text = self._usable_numbers()
		self.assertTrue(text.rstrip().endswith("To remove someone: REMOVE <number> (e.g. REMOVE 2). To add: ADD <phone> <name>."))

	def test_remove_by_number_asks_first_then_removes_on_yes(self):
		send(self.ada, self.customer, "CODE Friend one")
		send(self.ada, self.customer, "CODE Friend two")
		self._usable_numbers()  # 1 Primary, 2 Ada, 3 Bola

		prompt = send(self.primary, self.customer, "REMOVE 2")
		self.assertEqual(prompt, f"Remove Ada Member (Household, {self.ada_mask})? Reply YES to confirm or NO to cancel.")
		self.assertIsNotNone(self._active(self.ada))  # nothing happened yet
		self.assertEqual(len(self._codes(status="Active")), 2)

		reply = send(self.primary, self.customer, "YES")
		self.assertEqual(reply, "Removed Ada Member (Household). 2 unused access code(s) cancelled.\nHousehold now: 1 of 3 authorised.")
		self.assertIsNone(self._active(self.ada))
		self.assertEqual(len(self._codes(status="Cancelled")), 2)
		self.assertIsNotNone(self._active(self.bola))  # nobody else touched
		self.assertIn("1 of 3 authorised", send(self.primary, self.customer, "USERS"))

	def test_remove_by_phone_still_works_and_also_asks_first(self):
		prompt = send(self.primary, self.customer, f"REMOVE {self.ada_phone}")
		self.assertIn("Remove Ada Member (Household,", prompt)
		self.assertIn("Reply YES to confirm or NO to cancel.", prompt)
		self.assertIsNotNone(self._active(self.ada))
		self.assertIn("Removed Ada Member", send(self.primary, self.customer, "yes"))  # case-insensitive
		self.assertIsNone(self._active(self.ada))

	def test_a_member_without_code_rights_can_be_removed_too(self):
		self._usable_numbers()
		self.assertIn("Remove Bola Member (Staff,", send(self.primary, self.customer, "REMOVE 3"))
		reply = send(self.primary, self.customer, "YES")
		self.assertIn("Removed Bola Member (Staff). 0 unused access code(s) cancelled.", reply)
		self.assertIsNone(self._active(self.bola))

	def test_menu_number_form(self):
		self._usable_numbers()
		number = next(n for n, cid in commands.numbered_menu(self.primary.name, self.customer.name).items() if cid == "REMOVE")
		label, parts = commands.dispatch(self.primary.name, self.customer.name, f"{number} 2")
		self.assertIn("Remove Ada Member", parts[0])
		self.assertEqual(label, "REMOVE")


class TestConfirmation(RemoveBase):
	def test_no_cancels(self):
		self._usable_numbers()
		send(self.primary, self.customer, "REMOVE 2")
		self.assertEqual(send(self.primary, self.customer, "NO"), "Cancelled. Nobody was removed.")
		self.assertIsNotNone(self._active(self.ada))
		# the confirmation is gone: a later YES is just an unknown command
		self.assertIn("Unknown command", send(self.primary, self.customer, "YES"))
		self.assertIsNotNone(self._active(self.ada))

	def test_confirmation_expires_after_ten_minutes(self):
		self._usable_numbers()
		send(self.primary, self.customer, "REMOVE 2")
		later = add_to_date(now_datetime(), minutes=11)
		with patch.object(household, "now_datetime", return_value=later):
			reply = send(self.primary, self.customer, "YES")
		self.assertIn("expired", reply)
		self.assertIn("nobody was removed", reply)
		self.assertIsNotNone(self._active(self.ada))

	def test_confirmation_still_valid_inside_ten_minutes(self):
		self._usable_numbers()
		send(self.primary, self.customer, "REMOVE 2")
		soon = add_to_date(now_datetime(), minutes=9)
		with patch.object(household, "now_datetime", return_value=soon):
			self.assertIn("Removed Ada Member", send(self.primary, self.customer, "YES"))

	def test_yes_without_a_pending_removal_is_not_special(self):
		self.assertIn("Unknown command", send(self.primary, self.customer, "YES"))
		self.assertIn("Unknown command", send(self.primary, self.customer, "NO"))

	def test_a_new_remove_replaces_the_pending_one(self):
		self._usable_numbers()
		send(self.primary, self.customer, "REMOVE 2")
		self.assertIn("Remove Bola Member", send(self.primary, self.customer, "REMOVE 3"))
		self.assertIn("Removed Bola Member", send(self.primary, self.customer, "YES"))
		self.assertIsNotNone(self._active(self.ada))

	def test_person_who_left_before_yes_is_not_removed_again(self):
		self._usable_numbers()
		send(self.primary, self.customer, "REMOVE 2")
		unit = frappe.get_doc("Unit", self.unit.name)
		for row in unit.occupants:
			if row.contact == self.ada.name:
				row.active_to = frappe.utils.add_days(frappe.utils.today(), -1)
		unit.save()
		self.assertIn("no longer in the household", send(self.primary, self.customer, "YES"))

	def test_pending_is_per_person(self):
		self._usable_numbers()
		send(self.primary, self.customer, "REMOVE 2")
		reply = send(self.ada, self.customer, "YES")  # not hers to confirm: a member just gets her own menu
		self.assertIn("Reply with any of these", reply)
		self.assertNotIn("Removed", reply)
		self.assertIsNotNone(self._active(self.ada))


class TestRefusals(RemoveBase):
	def test_primary_cannot_remove_themselves_by_number_or_phone(self):
		self._usable_numbers()
		for text in ("REMOVE 1", f"REMOVE {self.primary_phone}"):
			reply = send(self.primary, self.customer, text)
			self.assertIn("can't be removed through WhatsApp", reply, text)
			self.assertIn("estate office", reply, text)
		self.assertIsNotNone(self._active(self.primary))
		self.assertIn("Unknown command", send(self.primary, self.customer, "YES"))  # nothing was queued

	def test_out_of_range_number(self):
		self._usable_numbers()
		for n in (4, 9, 0):
			self.assertEqual(send(self.primary, self.customer, f"REMOVE {n}"), f"No member number {n} — send USERS to see the list.")

	def test_unknown_phone(self):
		self.assertIn("couldn't find", send(self.primary, self.customer, f"REMOVE {unique_phone()}"))

	def test_usage_when_no_argument(self):
		self.assertIn("Usage: REMOVE", send(self.primary, self.customer, "REMOVE"))

	def test_non_primary_member_is_refused(self):
		self._usable_numbers()
		for text in ("REMOVE 2", "REMOVE 3", f"REMOVE {self.bola_phone}", "REMOVE"):
			self.assertEqual(
				send(self.ada, self.customer, text),
				"Only the primary resident, Primary, can view or manage household members.",
				text,
			)
		self.assertIsNotNone(self._active(self.bola))


class TestListChangedBetweenUsersAndRemove(RemoveBase):
	def test_list_that_changed_is_shown_again_instead_of_removing_the_wrong_person(self):
		self._usable_numbers()  # 1 Primary, 2 Ada, 3 Bola
		# Ada leaves (desk edit) before the primary types REMOVE 2: position 2 is now Bola.
		unit = frappe.get_doc("Unit", self.unit.name)
		for row in unit.occupants:
			if row.contact == self.ada.name:
				row.active_to = frappe.utils.add_days(frappe.utils.today(), -1)
		unit.save()

		reply = send(self.primary, self.customer, "REMOVE 2")
		self.assertIn("list has changed", reply)
		self.assertIn("Household members", reply)  # the list is shown again
		self.assertNotIn("Ada Member", reply)
		self.assertNotIn("Reply YES", reply)  # no confirmation was started
		self.assertIn("Unknown command", send(self.primary, self.customer, "YES"))
		self.assertIsNotNone(self._active(self.bola))  # the wrong person was NOT removed

		# The re-shown list is the new reference: REMOVE 2 now means Bola, as displayed.
		self.assertIn("Remove Bola Member", send(self.primary, self.customer, "REMOVE 2"))

	def test_someone_added_after_users_also_counts_as_changed(self):
		self._usable_numbers()
		send(self.primary, self.customer, f"ADD {unique_phone()} Newcomer")
		reply = send(self.primary, self.customer, "REMOVE 2")
		self.assertIn("list has changed", reply)
		self.assertIn("Newcomer", reply)
		self.assertIsNotNone(self._active(self.ada))

	def test_remove_by_number_without_having_seen_the_list_shows_it(self):
		reply = send(self.primary, self.customer, "REMOVE 2")
		self.assertIn("Household members", reply)
		self.assertNotIn("Reply YES", reply)
		self.assertIsNotNone(self._active(self.ada))
		self.assertIn("Remove Ada Member", send(self.primary, self.customer, "REMOVE 2"))

	def test_primary_cannot_be_targeted_even_by_a_stale_number(self):
		self._usable_numbers()
		unit = frappe.get_doc("Unit", self.unit.name)
		for row in unit.occupants:
			if row.contact == self.ada.name:
				row.active_to = frappe.utils.add_days(frappe.utils.today(), -1)
		unit.save()
		self.assertIn("can't be removed through WhatsApp", send(self.primary, self.customer, "REMOVE 1"))
