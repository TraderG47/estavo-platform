"""Account status in calendar months (spec §2), per Unit, LAWMA excluded."""

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_months, get_first_day, today

from estate_ops.utils.account_status import get_customer_account_status
from estate_ops.utils.estate_test_fixtures import add_occupant, make_company, make_contact, make_customer, make_invoice, make_unit, set_estate_setting, unique_phone


def first_of(months_ago):
	return get_first_day(add_months(today(), -months_ago))


class TestAccountStatus(IntegrationTestCase):
	def setUp(self):
		self.company = make_company()
		self.customer = make_customer(f"Status Test {frappe.generate_hash(length=6)}")
		self.unit = make_unit(self.company)
		add_occupant(self.unit, make_contact("Stat", unique_phone()), self.customer, role="Primary Resident", is_primary=1)

	def tearDown(self):
		frappe.db.rollback()

	def status(self, customer=None, unit=None):
		return get_customer_account_status((customer or self.customer).name, (unit or self.unit).name)

	def bill(self, months_ago, kind="Estate", customer=None, unit=None, amount=1000):
		return make_invoice(self.company, (customer or self.customer).name, (unit or self.unit).name, first_of(months_ago), amount, kind)

	def test_no_invoices_is_active(self):
		result = self.status()
		self.assertEqual((result["status"], result["months_owed"]), ("Active", 0))
		self.assertIsNone(result["oldest_overdue_invoice"])

	def test_not_yet_due_is_active(self):
		make_invoice(self.company, self.customer.name, self.unit.name, add_months(first_of(0), 1))
		self.assertEqual(self.status()["status"], "Active")

	def test_due_today_counts_as_owed_but_one_or_two_months_is_grace(self):
		self.bill(0)  # due the 1st of this month
		result = self.status()
		self.assertEqual((result["status"], result["months_owed"]), ("Grace", 1))
		self.bill(1)
		result = self.status()
		self.assertEqual((result["status"], result["months_owed"]), ("Grace", 2))

	def test_three_months_owed_is_suspended(self):
		for ago in (2, 1, 0):
			self.bill(ago)
		result = self.status()
		self.assertEqual((result["status"], result["months_owed"]), ("Suspended", 3))
		self.assertIsNone(result["suspends_on"])

	def test_two_invoices_due_the_same_month_count_once(self):
		self.bill(1)
		self.bill(1, amount=500)
		self.assertEqual(self.status()["months_owed"], 1)

	def test_the_january_example(self):
		# January's bill is due 1 Feb; unpaid on 1 April (Jan+Feb+Mar all due) -> suspended.
		from estate_ops.utils import account_status as a

		rows = [frappe._dict(due_date=d) for d in ("2027-02-01", "2027-03-01")]
		self.assertEqual(str(a.suspension_date(rows, 3)), "2027-04-01")

	def test_grace_reports_the_date_services_will_be_withdrawn(self):
		self.bill(1)
		self.bill(0)
		result = self.status()
		self.assertEqual(result["status"], "Grace")
		self.assertEqual(result["suspends_on"], add_months(first_of(0), 1))
		self.assertEqual(result["total_owed"], 2000)

	def test_lawma_is_left_out(self):
		for ago in (2, 1, 0):
			self.bill(ago, kind="LAWMA")
		self.assertEqual(self.status()["status"], "Active")

	def test_partial_payment_does_not_reset_the_clock(self):
		from estate_ops.utils.estate_test_fixtures import pay_invoice

		first = self.bill(2)
		self.bill(1)
		self.bill(0)
		pay_invoice(first, 400)  # the oldest still has 600 outstanding
		self.assertEqual(self.status()["months_owed"], 3)

	def test_other_units_do_not_count(self):
		other = make_unit(self.company)
		for ago in (2, 1, 0):
			self.bill(ago, unit=other)
		self.assertEqual(self.status()["status"], "Active")

	def test_landlord_owner_billed_arrears_never_suspend_the_tenant(self):
		landlord = make_customer(f"Landlord {frappe.generate_hash(length=5)}")
		for ago in (2, 1, 0):
			self.bill(ago, customer=landlord)  # owner-billed charges on the tenant's unit, on the landlord's account
		self.assertEqual(self.status()["status"], "Active")
		self.assertEqual(self.status(landlord)["status"], "Suspended")  # the landlord's own account

	def test_owner_occupier_single_account_counts_everything(self):
		for ago in (2, 1):
			self.bill(ago)
		self.bill(0, kind="Levy")  # an owner-billed levy on the same account
		self.assertEqual(self.status()["status"], "Suspended")

	def test_force_active_override_wins(self):
		for ago in (2, 1, 0):
			self.bill(ago)
		frappe.db.set_value("Customer", self.customer.name, "estate_status_override", "Force Active")
		self.assertEqual(self.status()["status"], "Active")

	def test_force_suspended_override_wins_with_no_invoices(self):
		frappe.db.set_value("Customer", self.customer.name, "estate_status_override", "Force Suspended")
		self.assertEqual(self.status()["status"], "Suspended")

	def test_disabled_flag_is_never_consulted(self):
		frappe.db.set_value("Customer", self.customer.name, "disabled", 1)
		self.assertEqual(self.status()["status"], "Active")

	def test_late_after_months_is_a_setting(self):
		set_estate_setting(self, self.company, late_after_months=2)
		self.bill(1)
		self.bill(0)
		self.assertEqual(self.status()["status"], "Suspended")
