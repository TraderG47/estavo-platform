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

	def test_owner_defaults_from_building(self):
		unit = frappe.get_doc(
			{
				"doctype": "Unit",
				"unit_name": f"Test Unit {frappe.generate_hash(length=6)}",
				"company": self.company,
				"building": self.building.name,
			}
		).insert(ignore_permissions=True)
		self.assertEqual(unit.owner_customer, self.owner_customer.name)

	def test_owner_occupied_sets_occupant_to_owner(self):
		unit = frappe.get_doc(
			{
				"doctype": "Unit",
				"unit_name": f"Test Unit {frappe.generate_hash(length=6)}",
				"company": self.company,
				"building": self.building.name,
				"owner_occupied": 1,
			}
		).insert(ignore_permissions=True)
		self.assertEqual(unit.occupant, unit.owner_customer)

	def test_fourth_authorised_requester_is_refused(self):
		frappe.get_doc(
			{"doctype": "Estate Settings", "company": self.company, "max_code_requesters_per_unit": 3}
		).insert(ignore_permissions=True)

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
		name = "Test Estate Co"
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
