import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from estate_ops.utils.account_status import get_customer_account_status


class TestAccountStatus(IntegrationTestCase):
	def setUp(self):
		self.company = self._make_company()
		self.customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": f"Status Test {frappe.generate_hash(length=6)}",
				"customer_type": "Individual",
			}
		).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.rollback()

	def test_no_invoices_is_active(self):
		result = get_customer_account_status(self.customer.name)
		self.assertEqual(result["status"], "Active")
		self.assertIsNone(result["oldest_overdue_invoice"])

	def test_overdue_within_grace_is_grace(self):
		self._set_grace_days(14)
		self._make_overdue_invoice(due_days_ago=5)
		result = get_customer_account_status(self.customer.name)
		self.assertEqual(result["status"], "Grace")
		self.assertEqual(result["days_overdue"], 5)

	def test_overdue_beyond_grace_is_suspended(self):
		self._set_grace_days(14)
		self._make_overdue_invoice(due_days_ago=20)
		result = get_customer_account_status(self.customer.name)
		self.assertEqual(result["status"], "Suspended")

	def test_force_active_override_wins_regardless_of_ledger(self):
		self._set_grace_days(14)
		self._make_overdue_invoice(due_days_ago=100)
		frappe.db.set_value("Customer", self.customer.name, "estate_status_override", "Force Active")
		result = get_customer_account_status(self.customer.name)
		self.assertEqual(result["status"], "Active")

	def test_force_suspended_override_wins_even_with_no_invoices(self):
		frappe.db.set_value(
			"Customer", self.customer.name, "estate_status_override", "Force Suspended"
		)
		result = get_customer_account_status(self.customer.name)
		self.assertEqual(result["status"], "Suspended")

	def test_disabled_flag_is_never_consulted(self):
		# Disabling a Customer must not, by itself, change the computed
		# status — the spec explicitly forbids using `disabled` for this.
		frappe.db.set_value("Customer", self.customer.name, "disabled", 1)
		result = get_customer_account_status(self.customer.name)
		self.assertEqual(result["status"], "Active")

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

	def _set_grace_days(self, days):
		if frappe.db.exists("Estate Settings", self.company):
			frappe.db.set_value("Estate Settings", self.company, "grace_days", days)
		else:
			frappe.get_doc(
				{"doctype": "Estate Settings", "company": self.company, "grace_days": days}
			).insert(ignore_permissions=True)

	def _make_overdue_invoice(self, due_days_ago):
		# income_account is set explicitly rather than relying on ERPNext's
		# Item/Item Group default-account resolution, which depends on
		# Setup Wizard state these tests don't go through.
		income_account = frappe.db.get_value("Company", self.company, "default_income_account")
		back_then = add_days(today(), -due_days_ago)
		invoice = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": self.customer.name,
				"company": self.company,
				"posting_date": back_then,
				"due_date": back_then,
				"currency": "NGN",
				"selling_price_list": "Standard Selling",
				"set_posting_time": 1,
				"items": [
					{
						"item_code": self._test_item(),
						"qty": 1,
						"rate": 1000,
						"income_account": income_account,
					}
				],
			}
		)
		invoice.insert(ignore_permissions=True)
		invoice.submit()
		return invoice

	def _test_item(self):
		code = "Estate Ops Test Item"
		if not frappe.db.exists("Item", code):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": code,
					"item_group": "All Item Groups",
					"stock_uom": "Nos",
					"is_stock_item": 0,
				}
			).insert(ignore_permissions=True)
		return code
