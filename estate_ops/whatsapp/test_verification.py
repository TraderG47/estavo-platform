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
	verification.MAX_PROMPTS_PER_DAY attempts per day."""

	def setUp(self):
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
		self.assertIn("Are you Dapo", reply)
		self.assertIn(self.unit.name, reply)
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

	def test_no_leaves_unverified_and_alerts_office(self):
		self._add_occupant(active_to=None, verified=0)
		row = resolve_active_occupant_row(self.phone)

		before_issue_count = frappe.db.count("Issue")
		reply_parts = verification.handle_unverified_message(row, "no")
		self.assertEqual(reply_parts, [verification.NO_REPLY_ACK])

		occupant = frappe.get_all(
			"Unit Occupant",
			filters={"contact": self.contact.name, "parent": self.unit.name},
			fields=["whatsapp_verified", "verification_alert_sent"],
		)[0]
		self.assertEqual(occupant.whatsapp_verified, 0)
		self.assertEqual(occupant.verification_alert_sent, 1)
		self.assertEqual(frappe.db.count("Issue"), before_issue_count + 1)

		# Look the Issue up by this test's unit, not "the last one created": leaked
		# rows from other runs can sort after it (e.g. stamped before a time-zone change).
		issue = frappe.get_doc(
			"Issue", frappe.get_all("Issue", filters={"subject": ["like", f"%{self.unit.name}%"]}, pluck="name")[0]
		)
		self.assertEqual(issue.priority, "High")
		self.assertIn(self.unit.name, issue.subject)

	def test_fourth_prompt_attempt_in_a_day_falls_back_to_contact_office(self):
		self._add_occupant(active_to=None, verified=0)
		row = resolve_active_occupant_row(self.phone)

		for _ in range(verification.MAX_PROMPTS_PER_DAY):
			reply_parts = verification.handle_unverified_message(row, "huh?")
			self.assertIn("Are you Dapo", reply_parts[0])

		reply_parts = verification.handle_unverified_message(row, "huh?")
		self.assertEqual(reply_parts[0], commands.UNREGISTERED_REPLY)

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
