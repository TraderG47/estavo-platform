"""The Deputy role, codes-only Household/Staff, whole-household move-out and the change of
Primary Resident (spec §1, §3, §6)."""

from unittest.mock import patch

import frappe
from frappe.utils import today

from estate_ops.access import deputy, household, service
from estate_ops.access.test_occupancy_model import OccupancyBase, send
from estate_ops.utils.estate_test_fixtures import add_occupant, make_contact, set_estate_setting, unique_phone
from estate_ops.whatsapp import audience as aud
from estate_ops.whatsapp import commands, notify

ENQUEUE = "estate_ops.whatsapp.notify.enqueue_role_change"


class DeputyBase(OccupancyBase):
	def row(self, contact, unit=None):
		doc = frappe.get_doc("Unit", (unit or self.unit).name)
		return next(r for r in doc.occupants if r.contact == contact.name)

	def role(self, contact):
		return self.row(contact).role

	def appoint(self, contact):
		return deputy.appoint_deputy(self.unit.name, self.row(contact).name, "Test")


class TestAppointing(DeputyBase):
	def test_primary_appoints_by_whatsapp_with_yes_no_and_it_is_recorded(self):
		send(self.rita, self.customer, "USERS")
		prompt = send(self.rita, self.customer, "DEPUTY 2")
		self.assertIn("Reply YES to confirm", prompt)
		self.assertEqual(self.role(self.ada), "Household")  # nothing happens before YES
		with patch(ENQUEUE) as told:
			self.assertIn("is now your deputy", send(self.rita, self.customer, "YES"))
		row = self.row(self.ada)
		self.assertEqual(row.role, "Deputy")
		self.assertIn("Rita", row.role_changed_by)
		self.assertTrue(row.role_changed_on)
		self.assertTrue(row.can_generate_codes)
		self.assertEqual(told.call_args.args[3], "Deputy")  # the new Deputy is told
		self.assertIn("manage the household and pay bills", told.call_args.args[4])

	def test_no_cancels(self):
		send(self.rita, self.customer, "USERS")
		send(self.rita, self.customer, "DEPUTY 2")
		self.assertIn("Cancelled", send(self.rita, self.customer, "NO"))
		self.assertEqual(self.role(self.ada), "Household")

	def test_by_phone(self):
		phone = frappe.db.get_value("Contact", self.ada.name, "mobile_no")
		self.assertIn("Reply YES", send(self.rita, self.customer, f"DEPUTY {phone}"))

	def test_must_be_a_verified_active_member(self):
		unverified = make_contact("Una", unique_phone())
		add_occupant(self.unit, unverified, self.customer, role="Household", whatsapp_verified=0)
		with self.assertRaises(frappe.ValidationError):
			self.appoint(unverified)
		send(self.rita, self.customer, "USERS")
		members = household.active_members(self.unit.name)
		number = next(i for i, m in enumerate(members, 1) if m.contact == unverified.name)
		self.assertIn("must first confirm", send(self.rita, self.customer, f"DEPUTY {number}"))
		with self.assertRaises(frappe.ValidationError):  # nor can the desk set it by hand
			unit = frappe.get_doc("Unit", self.unit.name)
			next(r for r in unit.occupants if r.contact == unverified.name).role = "Deputy"
			unit.save()

	def test_one_deputy_at_most(self):
		self.appoint(self.ada)
		with self.assertRaises(frappe.ValidationError):
			self.appoint(self.sam)
		send(self.rita, self.customer, "USERS")
		members = household.active_members(self.unit.name)
		number = next(i for i, m in enumerate(members, 1) if m.contact == self.sam.name)
		self.assertIn("already has a deputy", send(self.rita, self.customer, f"DEPUTY {number}"))
		unit = frappe.get_doc("Unit", self.unit.name)  # and the desk cannot make two either
		next(r for r in unit.occupants if r.contact == self.sam.name).role = "Deputy"
		with self.assertRaises(frappe.ValidationError):
			unit.save()

	def test_the_deputy_counts_towards_the_authorised_requesters(self):
		set_estate_setting(self, self.company, max_code_requesters_per_unit=2)  # Rita + Ada already
		with self.assertRaises(frappe.ValidationError):
			self.appoint(self.sam)  # Sam would be a third

	def test_removing_makes_them_household_again_and_tells_them(self):
		self.appoint(self.ada)
		send(self.rita, self.customer, "DEPUTY REMOVE")
		with patch(ENQUEUE) as told:
			self.assertIn("no longer your deputy", send(self.rita, self.customer, "YES"))
		self.assertEqual(self.role(self.ada), "Household")
		self.assertTrue(self.row(self.ada).can_generate_codes)  # keeps code rights
		self.assertEqual(told.call_args.args[3], "Household")
		self.assertIn("no longer manage", told.call_args.args[4])

	def test_desk_can_appoint_and_remove(self):
		frappe.set_user(self._user("Estate Office"))
		deputy.appoint_from_desk(self.unit.name, self.row(self.ada).name)
		self.assertEqual(self.role(self.ada), "Deputy")
		self.assertTrue(self.row(self.ada).role_changed_by)
		deputy.remove_from_desk(self.unit.name)
		self.assertEqual(self.role(self.ada), "Household")
		frappe.set_user(self._user("Finance Office"))
		with self.assertRaises(frappe.PermissionError):
			deputy.appoint_from_desk(self.unit.name, self.row(self.ada).name)


class TestDeputyPowers(DeputyBase):
	def setUp(self):
		super().setUp()
		self.appoint(self.ada)

	def test_the_deputy_has_the_primary_residents_menu_except_deputy(self):
		self.assertEqual(aud.audience_for(self.ada.name, self.customer.name), aud.PRIMARY)
		text = send(self.ada, self.customer, "HELP")
		for word in ("BALANCE", "STATUS", "STATEMENT", "RECEIPT", "PAY", "REPORT <description>", "LOGIN", "RESET", "CODE <visitor>", "USERS", "ADD <phone>", "REMOVE <number>"):
			self.assertIn(word, text, word)
		self.assertNotIn("DEPUTY", text)
		self.assertIn("DEPUTY", send(self.rita, self.customer, "HELP"))
		self.assertIn("Your outstanding balance", send(self.ada, self.customer, "BALANCE"))

	def test_the_deputy_cannot_appoint_or_remove_a_deputy(self):
		self.assertIn("Only the primary resident can appoint or remove a deputy", send(self.ada, self.customer, "DEPUTY REMOVE"))
		self.assertIn("Only the primary resident can appoint or remove a deputy", send(self.ada, self.customer, "DEPUTY 3"))

	def test_the_deputy_cannot_remove_or_demote_the_primary_resident(self):
		send(self.ada, self.customer, "USERS")
		self.assertIn("can't be removed", send(self.ada, self.customer, "REMOVE 1"))
		phone = frappe.db.get_value("Contact", self.rita.name, "mobile_no")
		self.assertIn("can't be removed", send(self.ada, self.customer, f"REMOVE {phone}"))
		self.assertEqual(self.role(self.rita), "Primary Resident")

	def test_the_deputy_can_add_and_see_the_household(self):
		self.assertIn("Household members", send(self.ada, self.customer, "USERS"))
		self.assertIn("Done. Ask Tunde Bello to send HELP", send(self.ada, self.customer, f"ADD {unique_phone()} Tunde Bello"))

	def test_the_deputy_sees_every_household_code(self):
		send(self.rita, self.customer, "CODE Plumber")
		self.assertIn("Plumber", send(self.ada, self.customer, "CODES"))

	def test_special_codes_only_if_separately_granted(self):
		self.assertIn("not authorised for special codes", send(self.ada, self.customer, "SPECIAL Plumbers 2 1d"))
		unit = frappe.get_doc("Unit", self.unit.name)
		self.row_in(unit, self.ada).can_generate_special_codes = 1
		unit.save()
		self.assertIn("Access code:", send(self.ada, self.customer, "SPECIAL Plumbers 2 1d"))

	def row_in(self, unit, contact):
		return next(r for r in unit.occupants if r.contact == contact.name)

	def test_demoting_to_household_keeps_special_rights(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		self.row_in(unit, self.ada).can_generate_special_codes = 1
		unit.save()
		deputy.remove_deputy(self.unit.name, "Test")
		self.assertTrue(self.row(self.ada).can_generate_special_codes)

	def test_billing_notices_go_to_both_never_to_household_or_staff(self):
		got = [c for c, _co in notify.billing_recipients(self.customer.name)]
		self.assertEqual(set(got), {self.rita.name, self.ada.name})
		self.assertNotIn(self.sam.name, got)
		self.assertEqual(notify.customer_recipient(self.customer.name)[0], self.rita.name)  # invoices/receipts: primary only

	def test_both_get_a_portal_login_of_their_own_and_it_goes_when_demoted(self):
		rita_user, ada_user = (frappe.db.get_value("Contact", c.name, "user") for c in (self.rita, self.ada))
		self.assertTrue(rita_user and ada_user)
		self.assertNotEqual(rita_user, ada_user)
		self.assertEqual(frappe.db.get_value("User", ada_user, "enabled"), 1)
		deputy.remove_deputy(self.unit.name, "Test")
		self.assertEqual(frappe.db.get_value("User", ada_user, "enabled"), 0)
		self.appoint(self.ada)
		self.assertEqual(frappe.db.get_value("User", ada_user, "enabled"), 1)  # comes back if re-appointed

	def test_self_dealing_guard_treats_the_deputy_like_the_primary(self):
		staff = self._user("Estate Administrator")
		frappe.db.set_value("Contact", self.ada.name, "staff_user", staff)  # the manager lives here, as the Deputy
		frappe.set_user(staff)
		with self.assertRaises(frappe.PermissionError):
			deputy.change_primary_resident(self.unit.name, self.row(self.sam).name, "x")


class TestCodesOnlyMembers(DeputyBase):
	def test_household_and_staff_menus_are_codes_only_numbered_without_gaps(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		next(r for r in unit.occupants if r.contact == self.sam.name).can_generate_codes = 1
		unit.save()
		for member in (self.ada, self.sam):
			lines = send(member, self.customer, "HELP").splitlines()[1:]
			words = [l.split(". ", 1)[1].split(" ")[0] for l in lines]
			self.assertEqual(words, ["HELP", "CODE", "CODES", "CODES"], member.name)
			self.assertEqual([l.split(".")[0] for l in lines], ["0", "1", "2", "3"])
			self.assertNotIn("REPORT <description>", "\n".join(lines))

	def test_special_appears_when_granted(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		next(r for r in unit.occupants if r.contact == ada_name(self)).can_generate_special_codes = 1
		unit.save()
		self.assertIn("SPECIAL", send(self.ada, self.customer, "HELP"))

	def test_report_is_declined_with_the_new_message(self):
		from estate_ops.utils.address import unit_address

		subject = f"Gate broken {frappe.generate_hash(length=6)}"
		for member in (self.ada, self.sam):
			self.assertEqual(
				send(member, self.customer, f"REPORT {subject}"),
				f"Issues for {unit_address(self.unit.name)} are raised by the primary resident or deputy.",
			)
		self.assertEqual(frappe.db.count("Issue", {"subject": subject}), 0)
		self.assertIn("has been logged", send(self.rita, self.customer, f"REPORT {subject}"))

	def test_members_get_no_portal_login(self):
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.save()  # sync
		for member in (self.ada, self.sam):
			user = frappe.db.get_value("Contact", member.name, "user")
			self.assertFalse(user and frappe.db.get_value("User", user, "enabled"))


def ada_name(case):
	return case.ada.name


class TestMoveOut(DeputyBase):
	def move_out(self, contact):
		from estate_ops.portal.archive import archive_occupant

		set_estate_setting(self, self.company, enable_two_step_moveout=0)
		frappe.set_user(self._user("Estate Administrator"))
		try:
			return archive_occupant(self.unit.name, self.row(contact).name)
		finally:
			frappe.set_user("Administrator")

	def test_moving_out_the_primary_moves_out_everyone(self):
		self.appoint(self.ada)
		send(self.rita, self.customer, "CODE One")
		send(self.ada, self.customer, "CODE Two")
		users = [frappe.db.get_value("Contact", c.name, "user") for c in (self.rita, self.ada)]
		result = self.move_out(self.rita)
		self.assertEqual(result["household_moved_out"], 2)
		for c in (self.rita, self.ada, self.sam):
			self.assertEqual(frappe.db.get_value("Contact", c.name, "estate_resident_status"), "Former Resident")
			self.assertEqual(str(frappe.db.get_value("Contact", c.name, "estate_move_out_date")), today())
			self.assertIsNone(service.get_occupancy(c.name, None))
			self.assertEqual(commands.dispatch(c.name, self.customer.name, "HELP")[1], [commands.UNREGISTERED_REPLY])
		self.assertEqual({r["status"] for r in self._codes()}, {"Cancelled"})
		for user in users:
			self.assertEqual(frappe.db.get_value("User", user, "enabled"), 0)
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, "moved_out"), 1)  # billing stopped
		self.assertIsNone(frappe.db.get_value("Unit", self.unit.name, "occupant"))  # nobody is promoted

	def test_moving_out_one_deputy_household_or_staff_member_touches_nobody_else(self):
		self.appoint(self.ada)
		self.move_out(self.ada)
		self.assertEqual(frappe.db.get_value("Contact", self.ada.name, "estate_resident_status"), "Former Resident")
		for c in (self.rita, self.sam):
			self.assertNotEqual(frappe.db.get_value("Contact", c.name, "estate_resident_status"), "Former Resident")
		self.assertEqual(frappe.db.get_value("Customer", self.customer.name, "moved_out"), 0)
		self.move_out(self.sam)
		self.assertEqual(self.role(self.rita), "Primary Resident")


class TestChangePrimary(DeputyBase):
	def change(self, contact, reason="Rita is abroad", roles=("Estate Administrator",)):
		frappe.set_user(self._user(*roles))
		try:
			return deputy.change_primary_resident(self.unit.name, self.row(contact).name, reason)
		finally:
			frappe.set_user("Administrator")

	def test_roles_swap_and_the_account_stays(self):
		self.appoint(self.sam)  # an existing Deputy
		unit = frappe.get_doc("Unit", self.unit.name)
		unit_account = unit.occupant
		with patch(ENQUEUE) as told:
			result = self.change(self.ada)
		self.assertEqual(self.role(self.ada), "Primary Resident")
		self.assertEqual(self.role(self.rita), "Deputy")  # demoted, not moved out
		self.assertEqual(self.role(self.sam), "Household")  # the old Deputy
		self.assertTrue(self.row(self.sam).can_generate_codes)  # keeps code rights
		self.assertEqual(frappe.db.get_value("Unit", self.unit.name, "occupant"), unit_account)  # same Customer
		self.assertEqual(result["customer"], self.customer.name)
		self.assertNotEqual(frappe.db.get_value("Contact", self.rita.name, "estate_resident_status"), "Former Resident")
		rita_user = frappe.db.get_value("Contact", self.rita.name, "user")
		self.assertEqual(frappe.db.get_value("User", rita_user, "enabled"), 1)  # keeps a login with Deputy powers
		self.assertTrue(frappe.db.get_value("Contact", self.ada.name, "user"))
		self.assertEqual(aud.audience_for(self.rita.name, self.customer.name), aud.PRIMARY)
		row = self.row(self.ada)
		self.assertIn("Rita is abroad", row.role_change_reason)
		self.assertTrue(row.role_changed_by and row.role_changed_on)
		told_roles = {call.args[1]: call.args[3] for call in told.call_args_list}
		self.assertEqual(told_roles, {self.ada.name: "Primary Resident", self.rita.name: "Deputy", self.sam.name: "Household"})

	def test_the_chosen_member_may_be_the_deputy(self):
		self.appoint(self.ada)
		self.change(self.ada)
		self.assertEqual((self.role(self.ada), self.role(self.rita)), ("Primary Resident", "Deputy"))

	def test_former_primary_can_later_be_removed_like_any_member(self):
		self.change(self.ada)
		send(self.ada, self.customer, "USERS")
		members = household.active_members(self.unit.name)
		number = next(i for i, m in enumerate(members, 1) if m.contact == self.rita.name)
		send(self.ada, self.customer, f"REMOVE {number}")
		self.assertIn("Removed", send(self.ada, self.customer, "YES"))

	def test_estate_manager_only_with_a_reason_and_a_verified_member(self):
		for roles in (("Estate Office",), ("Finance Office",)):
			with self.assertRaises(frappe.PermissionError):
				self.change(self.ada, roles=roles)
		with self.assertRaises(frappe.ValidationError):
			self.change(self.ada, reason="  ")
		unverified = make_contact("Una", unique_phone())
		add_occupant(self.unit, unverified, self.customer, role="Household", whatsapp_verified=0)
		with self.assertRaises(frappe.ValidationError):
			self.change(unverified)
		with self.assertRaises(frappe.ValidationError):
			self.change(self.rita)  # already Primary

	def test_a_manager_cannot_do_it_on_their_own_household(self):
		staff = self._user("Estate Administrator")
		frappe.db.set_value("Contact", self.sam.name, "staff_user", staff)
		frappe.set_user(staff)
		with self.assertRaises(frappe.PermissionError):
			deputy.change_primary_resident(self.unit.name, self.row(self.ada).name, "x")
		frappe.set_user("Administrator")
		self.assertEqual(self.role(self.rita), "Primary Resident")


class TestRoleChangeMessage(DeputyBase):
	def send(self, contact):
		return notify.send_role_change(self.company, contact.name, "House 17, Unit 2", "Deputy", "You can now manage the household and pay bills.")

	def test_free_text_only_inside_the_24_hour_window(self):
		text = "Update from Kingsbay Estate: your role for House 17, Unit 2 is now Deputy. You can now manage the household and pay bills. Reply HELP to see what you can do."
		with patch("estate_ops.whatsapp.notify.client.send_text_message") as free, patch("estate_ops.whatsapp.notify.client.send_template_message") as tmpl:
			frappe.get_doc({"doctype": "WhatsApp Message Log", "message_id": frappe.generate_hash(length=12), "phone_number": "x", "message_body": "hi", "contact": self.ada.name}).insert(ignore_permissions=True)
			self.assertEqual(self.send(self.ada), "whatsapp")
		free.assert_called_once()
		self.assertEqual(free.call_args.args[1], text)
		tmpl.assert_not_called()

	def test_outside_the_window_the_template_is_used_with_its_three_values(self):
		set_estate_setting(self, self.company, wa_template_role_change="kingsbay_role_change")
		with patch("estate_ops.whatsapp.notify.client.send_text_message") as free, patch("estate_ops.whatsapp.notify.client.send_template_message") as tmpl:
			self.assertEqual(self.send(self.sam), "whatsapp")
		free.assert_not_called()
		self.assertEqual(tmpl.call_args.args[1], "kingsbay_role_change")
		self.assertEqual(tmpl.call_args.args[2], ["House 17, Unit 2", "Deputy", "You can now manage the household and pay bills."])

	def test_no_template_yet_and_no_window_means_no_whatsapp(self):
		with patch("estate_ops.whatsapp.notify.client.send_text_message") as free, patch("estate_ops.whatsapp.notify.client.send_template_message") as tmpl:
			self.assertEqual(self.send(self.sam), "none")
		free.assert_not_called()
		tmpl.assert_not_called()

	def test_every_role_change_has_an_explanation(self):
		for pair in (("Household", "Deputy"), ("Deputy", "Household"), ("Deputy", "Primary Resident"), ("Primary Resident", "Deputy"), ("Household", "Primary Resident")):
			self.assertTrue(deputy.role_text(*pair), pair)
