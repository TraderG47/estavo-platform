import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from estate_ops.whatsapp.contacts import active_customer_for_contact, normalize_phone, resolve_sender


class TestNormalizePhone(IntegrationTestCase):
	def test_strips_formatting_and_country_code(self):
		self.assertEqual(normalize_phone("+234 801 234 5678"), "8012345678")
		self.assertEqual(normalize_phone("08012345678"), "8012345678")
		self.assertEqual(normalize_phone("2348012345678"), "8012345678")

	def test_short_number_passthrough(self):
		self.assertEqual(normalize_phone("12345"), "12345")


class TestActiveOccupancyResolution(IntegrationTestCase):
	"""Covers the exact scenario the spec calls out: a reused phone number
	must never surface the previous occupant's data."""

	def setUp(self):
		self.company = self._make_company()
		self.old_customer = self._make_customer("Old Resident Test")
		self.new_customer = self._make_customer("New Resident Test")
		self.old_contact = self._make_contact("Old", "08011112222")
		# The old holder moved out, so the number can be recycled (one active Contact per number).
		frappe.db.set_value("Contact", self.old_contact.name, "estate_resident_status", "Former Resident")
		self.new_contact = self._make_contact("New", "08011112222")  # same number, reused
		self.unit = self._make_unit()

	def tearDown(self):
		frappe.db.rollback()

	def test_moved_out_occupant_is_not_resolved(self):
		self._add_occupant(
			self.unit, self.old_contact, self.old_customer, active_to=add_days(today(), -1)
		)
		self.unit.save(ignore_permissions=True)

		contact, customer = resolve_sender("08011112222")
		self.assertIsNone(contact)
		self.assertIsNone(customer)

	def test_new_active_occupant_resolves_even_with_a_stale_old_row(self):
		self._add_occupant(
			self.unit, self.old_contact, self.old_customer, active_to=add_days(today(), -1)
		)
		self._add_occupant(self.unit, self.new_contact, self.new_customer, active_to=None)
		self.unit.save(ignore_permissions=True)

		contact, customer = resolve_sender("08011112222")
		self.assertEqual(contact, self.new_contact.name)
		self.assertEqual(customer, self.new_customer.name)

	def test_active_customer_for_contact_returns_none_when_inactive(self):
		self._add_occupant(
			self.unit, self.old_contact, self.old_customer, active_to=add_days(today(), -1)
		)
		self.unit.save(ignore_permissions=True)
		self.assertIsNone(active_customer_for_contact(self.old_contact.name))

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

	def _make_customer(self, name):
		return frappe.get_doc(
			{"doctype": "Customer", "customer_name": name, "customer_type": "Individual"}
		).insert(ignore_permissions=True)

	def _make_contact(self, first_name, phone):
		from estate_ops.utils.estate_test_fixtures import retire_leftover_contacts

		retire_leftover_contacts(phone)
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

	def _add_occupant(self, unit, contact, customer, active_to, verified=True):
		unit.append(
			"occupants",
			{
				"contact": contact.name,
				"customer": customer.name,
				"role": "Household",
				"active_from": add_days(today(), -30),
				"active_to": active_to,
				"whatsapp_verified": 1 if verified else 0,
			},
		)
