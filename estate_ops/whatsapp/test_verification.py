import random

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from estate_ops.whatsapp import commands, verification
from estate_ops.whatsapp.contacts import resolve_active_occupant_row, resolve_sender


class TestWhatsAppVerificationFlow(IntegrationTestCase):
	"""Covers §3's sender-gating rule: unknown, inactive AND unverified
	numbers must never get account data. An active-but-unverified number
	instead gets the self-verification prompt (YES/NO), capped at
	verification.MAX_PROMPTS unanswered prompts."""

	def setUp(self):
		# the alert goes to the estate's own configured address, none is hard-coded (phase 4): give the test one
		frappe.conf["estate_ops_support_email"] = "support@example.com"
		self.addCleanup(frappe.conf.pop, "estate_ops_support_email", None)
		# verification.py deliberately commits after each step (matching
		# webhook.py's own commit-per-message durability, needed for real
		# idempotency against webhook retries) — which also means
		# tearDown's rollback can't undo it. A phone number unique per
		# test run keeps tests from colliding with earlier runs' now-
		# permanent rows instead of fighting that.
		self.phone = "0802" + str(random.randint(1000000, 9999999))
		self.company = self._make_company()
		self.customer = self._make_customer()
		self.contact = self._make_contact("Dapo", self.phone)
		self.unit = self._make_unit()

	def tearDown(self):
		frappe.db.rollback()

	def test_unknown_number_is_not_resolved(self):
		row = resolve_active_occupant_row("08099990000")
		self.assertIsNone(row)

	def test_moved_out_occupant_is_not_resolved(self):
		self._add_occupant(active_to=add_days(today(), -1), verified=1)
		row = resolve_active_occupant_row(self.phone)
		self.assertIsNone(row)

	def test_active_unverified_occupant_gets_prompt_not_account_data(self):
		self._add_occupant(active_to=None, verified=0)

		row = resolve_active_occupant_row(self.phone)
		self.assertIsNotNone(row)
		self.assertEqual(row.whatsapp_verified, 0)

		# resolve_sender (the gate normal command dispatch uses) must
		# refuse an unverified number outright.
		contact, customer = resolve_sender(self.phone)
		self.assertIsNone(contact)
		self.assertIsNone(customer)

		reply_parts = verification.handle_unverified_message(row, "hello")
		self.assertEqual(len(reply_parts), 1)
		reply = reply_parts[0]
		self.assertIn("resident record of Dapo", reply)
		from estate_ops.utils.address import unit_address

		self.assertIn(unit_address(self.unit.name), reply)
		self.assertIn("YES", reply)
		self.assertIn("NO", reply)
		# No balance/status/anything else leaked.
		self.assertNotIn("balance", reply.lower())

	def test_yes_verifies_stamps_timestamp_and_unlocks_normal_dispatch(self):
		self._add_occupant(active_to=None, verified=0)
		row = resolve_active_occupant_row(self.phone)

		reply_parts = verification.handle_unverified_message(row, "YES")
		self.assertTrue(any("HELP" in part or "BALANCE" in part for part in reply_parts))

		occupant = frappe.get_all(
			"Unit Occupant",
			filters={"contact": self.contact.name, "parent": self.unit.name},
			fields=["whatsapp_verified", "whatsapp_verified_on"],
		)[0]
		self.assertEqual(occupant.whatsapp_verified, 1)
		self.assertIsNotNone(occupant.whatsapp_verified_on)

		# Now unlocked for normal command dispatch.
		contact, customer = resolve_sender(self.phone)
		self.assertEqual(contact, self.contact.name)
		self.assertEqual(customer, self.customer.name)

		# Portal access is the Primary Resident's only: a Household member is verified
		# for WhatsApp but gets no Website User.
		self.assertFalse(frappe.db.get_value("Contact", self.contact.name, "user"))

	def _occupant_state(self):
		return frappe.db.get_value(
			"Unit Occupant", {"contact": self.contact.name, "parent": self.unit.name},
			["whatsapp_verified", "verification_alert_sent", "verification_prompt_count", "verification_prompt_sent_on", "name"], as_dict=True,
		)

	def test_no_blocks_the_number_without_deleting_anything(self):
		from unittest.mock import patch

		self._add_occupant(active_to=None, verified=0)
		row = resolve_active_occupant_row(self.phone)
		before_issue_count = frappe.db.count("Issue")

		with patch("estate_ops.whatsapp.verification.frappe.sendmail") as mail:
			reply_parts = verification.handle_unverified_message(row, "no")
		self.assertEqual(reply_parts, [verification.NO_REPLY_ACK])
		self.assertEqual(
			verification.NO_REPLY_ACK,
			"Thanks for letting us know. This number won't be linked to that household. If you live in the estate, please contact the estate office.",
		)
		mail.assert_called_once()

		# nothing deleted; still unverified
		self.assertTrue(frappe.db.exists("Contact", self.contact.name))
		state = self._occupant_state()
		self.assertEqual(state.whatsapp_verified, 0)
		self.assertEqual(frappe.db.count("Issue"), before_issue_count + 1)
		# denial recorded on the Contact, with date and number
		denied_on, number, reason = frappe.db.get_value(
			"Contact", self.contact.name, ["verification_denied_on", "verification_denied_number", "verification_block_reason"]
		)
		self.assertTrue(denied_on)
		self.assertEqual(number, self.phone)
		self.assertEqual(reason, "Replied NO")
		issue = frappe.get_doc("Issue", frappe.get_all("Issue", filters={"subject": ["like", f"%{self.unit.name}%"]}, pluck="name")[0])
		self.assertEqual(issue.priority, "High")

	def test_after_no_the_number_is_never_prompted_again_and_gets_not_registered(self):
		from unittest.mock import patch

		self._add_occupant(active_to=None, verified=0)
		row = resolve_active_occupant_row(self.phone)
		with patch("estate_ops.whatsapp.verification.frappe.sendmail"):
			verification.handle_unverified_message(row, "no")
		for text in ("hello", "YES", "HELP", "no"):
			self.assertEqual(verification.handle_unverified_message(row, text), [commands.UNREGISTERED_REPLY])
		self.assertEqual(self._occupant_state().whatsapp_verified, 0)

	def test_office_editing_the_number_lifts_the_block(self):
		from unittest.mock import patch

		self._add_occupant(active_to=None, verified=0)
		row = resolve_active_occupant_row(self.phone)
		with patch("estate_ops.whatsapp.verification.frappe.sendmail"):
			verification.handle_unverified_message(row, "no")
		self.assertTrue(verification.is_blocked(self.contact.name))
		new_phone = "0803" + str(random.randint(1000000, 9999999))
		frappe.db.set_value("Contact", self.contact.name, "mobile_no", new_phone)
		self.assertFalse(verification.is_blocked(self.contact.name))
		new_row = resolve_active_occupant_row(new_phone)
		self.assertIn("resident record of Dapo", verification.handle_unverified_message(new_row, "hi")[0])

	def test_office_clearing_the_denial_allows_a_fresh_prompt(self):
		from unittest.mock import patch

		self._add_occupant(active_to=None, verified=0)
		row = resolve_active_occupant_row(self.phone)
		with patch("estate_ops.whatsapp.verification.frappe.sendmail"):
			verification.handle_unverified_message(row, "no")
		verification.clear_block(self.contact.name)
		self.assertIn("resident record of Dapo", verification.handle_unverified_message(row, "hi")[0])

	def test_unanswered_prompt_expires_and_next_message_sends_it_again_up_to_three_times(self):
		from unittest.mock import patch

		self._add_occupant(active_to=None, verified=0)
		row = resolve_active_occupant_row(self.phone)

		def expire():
			frappe.db.set_value(
				"Unit Occupant", self._occupant_state().name, "verification_prompt_sent_on",
				frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-25),
			)

		with patch("estate_ops.whatsapp.verification.frappe.sendmail") as mail:
			for n in (1, 2, 3):
				self.assertIn("resident record of Dapo", verification.handle_unverified_message(row, "hello")[0])
				self.assertEqual(self._occupant_state().verification_prompt_count, n)
				# a message inside the 24h window repeats the prompt without counting
				self.assertIn("resident record of Dapo", verification.handle_unverified_message(row, "hello?")[0])
				self.assertEqual(self._occupant_state().verification_prompt_count, n)
				expire()
				verification.check_verification_timeouts()
				if n < 3:
					mail.assert_not_called()  # no alert until the third has gone unanswered
			# the third has lapsed: the hourly job flags the number to the office, once
			mail.assert_called_once()
			self.assertTrue(verification.is_blocked(self.contact.name))
			self.assertEqual(
				frappe.db.get_value("Contact", self.contact.name, "verification_block_reason"), "No reply after 3 prompts"
			)
			self.assertEqual(verification.handle_unverified_message(row, "hello"), [commands.UNREGISTERED_REPLY])
			verification.check_verification_timeouts()
			mail.assert_called_once()

	def test_fourth_message_after_three_lapsed_prompts_flags_even_before_the_job_runs(self):
		from unittest.mock import patch

		self._add_occupant(active_to=None, verified=0)
		row = resolve_active_occupant_row(self.phone)
		with patch("estate_ops.whatsapp.verification.frappe.sendmail") as mail:
			for _ in range(3):
				verification.handle_unverified_message(row, "hello")
				frappe.db.set_value("Unit Occupant", self._occupant_state().name, "verification_prompt_sent_on", frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-25))
			self.assertEqual(verification.handle_unverified_message(row, "hello"), [commands.UNREGISTERED_REPLY])
			mail.assert_called_once()
		self.assertTrue(verification.is_blocked(self.contact.name))

	def test_expiry_hours_is_configurable(self):
		self.assertEqual(verification.expiry_hours(self.unit.name), 24)
		frappe.get_doc({"doctype": "Estate Settings", "company": self.company, "verification_expiry_hours": 2}).insert(ignore_permissions=True) if not frappe.db.exists("Estate Settings", self.company) else frappe.db.set_value("Estate Settings", self.company, "verification_expiry_hours", 2)
		self.assertEqual(verification.expiry_hours(self.unit.name), 2)

	def test_yes_after_prompts_resets_the_count(self):
		self._add_occupant(active_to=None, verified=0)
		row = resolve_active_occupant_row(self.phone)
		verification.handle_unverified_message(row, "hello")
		verification.handle_unverified_message(row, "yes")
		state = self._occupant_state()
		self.assertEqual((state.whatsapp_verified, state.verification_prompt_count), (1, 0))

	# -- fixtures --------------------------------------------------------

	def _make_company(self):
		# Company.create_default_warehouses() hardcodes a Warehouse Type
		# "Transit" link, and several tests create Items, which need an
		# Item Group and UOM to exist. None of these are seeded outside
		# the Setup Wizard, which these tests bypass entirely.
		if not frappe.db.exists("Warehouse Type", "Transit"):
			frappe.get_doc({"doctype": "Warehouse Type", "name": "Transit"}).insert(ignore_permissions=True)
		if not frappe.db.exists("Item Group", "All Item Groups"):
			frappe.get_doc({"doctype": "Item Group", "item_group_name": "All Item Groups", "is_group": 1}).insert(ignore_permissions=True)
		if not frappe.db.exists("UOM", "Nos"):
			frappe.get_doc({"doctype": "UOM", "uom_name": "Nos"}).insert(ignore_permissions=True)
		for year in ("2025", "2026", "2027"):
			if not frappe.db.exists("Fiscal Year", year) and not frappe.db.exists(
				"Fiscal Year",
				{"year_start_date": ["<=", f"{year}-01-01"], "year_end_date": [">=", f"{year}-12-31"]},
			):  # an ERPNext test-records "_Test Fiscal Year" may already cover it
				frappe.get_doc(
					{
						"doctype": "Fiscal Year",
						"year": year,
						"year_start_date": f"{year}-01-01",
						"year_end_date": f"{year}-12-31",
					}
				).insert(ignore_permissions=True)
		if not frappe.db.exists("Price List", "Standard Selling"):
			frappe.get_doc(
				{
					"doctype": "Price List",
					"price_list_name": "Standard Selling",
					"currency": "NGN",
					"selling": 1,
				}
			).insert(ignore_permissions=True)
		for priority in ("Low", "Medium", "High", "Urgent"):
			if not frappe.db.exists("Issue Priority", priority):
				frappe.get_doc({"doctype": "Issue Priority", "name": priority}).insert(ignore_permissions=True)
		name = "Test Estate Co 2"
		if frappe.db.exists("Company", name):
			return name
		return frappe.get_doc(
			{"doctype": "Company", "company_name": name, "default_currency": "NGN", "country": "Nigeria"}
		).insert(ignore_permissions=True).name

	def _make_customer(self):
		return frappe.get_doc(
			{"doctype": "Customer", "customer_name": "Dapo Household", "customer_type": "Individual"}
		).insert(ignore_permissions=True)

	def _make_contact(self, first_name, phone):
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": first_name,
				"phone_nos": [{"phone": phone, "is_primary_mobile_no": 1}],
			}
		)
		contact.insert(ignore_permissions=True)
		return contact

	def _make_unit(self):
		building = frappe.get_doc(
			{
				"doctype": "Building",
				"building_name": f"Test Building {frappe.generate_hash(length=6)}",
				"company": self.company,
			}
		).insert(ignore_permissions=True)
		return frappe.get_doc(
			{
				"doctype": "Unit",
				"unit_name": f"Test Unit {frappe.generate_hash(length=6)}",
				"company": self.company,
				"building": building.name,
			}
		).insert(ignore_permissions=True)

	def _add_occupant(self, active_to, verified):
		self.unit.append(
			"occupants",
			{
				"contact": self.contact.name,
				"customer": self.customer.name,
				"role": "Household",
				"active_from": add_days(today(), -30),
				"active_to": active_to,
				"whatsapp_verified": verified,
			},
		)
		self.unit.save(ignore_permissions=True)
