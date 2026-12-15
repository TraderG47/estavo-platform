import frappe
from frappe.tests import UnitTestCase


class TestUnit(UnitTestCase):
	def setUp(self):
		self.company = self._make_company()
		self.owner_customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": f"Owner {frappe.generate_hash(length=6)}",
				"customer_type": "Individual",
			}
		).insert(ignore_permissions=True)
		self.building = frappe.get_doc(
			{
				"doctype": "Building",
				"building_name": f"Test Building {frappe.generate_hash(length=6)}",
				"company": self.company,
				"owner_customer": self.owner_customer.name,
			}
		).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.rollback()

	def test_the_buildings_owner_owns_the_unit_which_records_none(self):
		unit = frappe.get_doc(
			{
				"doctype": "Unit",
				"unit_name": f"Test Unit {frappe.generate_hash(length=6)}",
				"company": self.company,
				"building": self.building.name,
			}
		).insert(ignore_permissions=True)
		from estate_ops.utils import ownership

		self.assertFalse(unit.owner_customer)
		self.assertEqual(ownership.effective_owner(unit.name)[0], self.owner_customer.name)

	def test_owner_occupier_is_worked_out_from_the_primary_resident(self):
		unit = frappe.get_doc(
			{
				"doctype": "Unit",
				"unit_name": f"Test Unit {frappe.generate_hash(length=6)}",
				"company": self.company,
				"building": self.building.name,
			}
		)
		unit.append(
			"occupants",
			{"contact": self._make_contact(1), "customer": self.owner_customer.name, "role": "Primary Resident", "active_from": frappe.utils.add_days(frappe.utils.today(), -1)},
		)
		unit.insert(ignore_permissions=True)
		self.assertEqual((unit.owner_occupied, unit.occupant, unit.status), (1, self.owner_customer.name, "Occupied"))

	def test_fourth_authorised_requester_is_refused(self):
		from estate_ops.utils.estate_test_fixtures import set_estate_setting

		set_estate_setting(self, self.company, max_code_requesters_per_unit=3)

		unit = frappe.get_doc(
			{
				"doctype": "Unit",
				"unit_name": f"Test Unit {frappe.generate_hash(length=6)}",
				"company": self.company,
				"building": self.building.name,
			}
		)
		for i in range(4):
			unit.append(
				"occupants",
				{
					"contact": self._make_contact(i),
					"customer": self.owner_customer.name,
					"role": "Household",
					"can_generate_codes": 1,
				},
			)

		with self.assertRaises(frappe.ValidationError):
			unit.insert(ignore_permissions=True)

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

	def _make_contact(self, i):
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": f"Requester{i}-{frappe.generate_hash(length=4)}",
			}
		)
		contact.insert(ignore_permissions=True)
		return contact.name
