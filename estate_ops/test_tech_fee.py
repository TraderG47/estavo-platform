"""The Technology Service Fee (spec 9.3): the invoice line, fee first, the gateway charge, both legs, the statement and
the unpaid-fee restriction."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from estate_ops import tech_fee
from estate_ops.billing.setup import setup_billing
from estate_ops.utils.estate_test_fixtures import make_company, make_contact, make_customer, make_invoice, make_unit, pay_invoice

COMPANY = "Tech Fee Test Estate"
PERCENT = {"basis": "percent", "value": 5, "unpaid_days": 14}
FIXED = {"basis": "fixed", "value": 50000, "unpaid_days": 14}  # ₦500 per invoice


class TechFeeBase(IntegrationTestCase):
	terms = PERCENT

	def setUp(self):
		frappe.set_user("Administrator")
		make_company(COMPANY)
		setup_billing(COMPANY)
		self.addCleanup(frappe.db.rollback)
		p = patch.object(tech_fee, "terms", side_effect=lambda: self.terms)
		p.start()
		self.addCleanup(p.stop)
		self.customer = make_customer(f"Fee Payer {frappe.generate_hash(length=5)}")
		self.unit = make_unit(COMPANY, unit_type="Standalone", building_type="Standalone")

	def invoice(self, amount=10000, kind="Estate", due=None):
		return make_invoice(COMPANY, self.customer.name, self.unit.name, due or add_days(today(), 10), amount=amount, kind=kind)

	def fee_lines(self, inv):
		return [i for i in inv.items if i.item_code == tech_fee.ITEM]


class TestInvoiceLine(TechFeeBase):
	def test_a_percentage_fee_line_credits_the_flexsource_payable(self):
		inv = self.invoice(10000)
		(line,) = self.fee_lines(inv)
		self.assertEqual((line.amount, inv.estavo_tech_fee, inv.grand_total), (500, 500, 10500))
		self.assertTrue(line.income_account.startswith(tech_fee.PAYABLE))
		credit = frappe.db.get_value("GL Entry", {"voucher_no": inv.name, "account": line.income_account, "is_cancelled": 0}, "credit")
		self.assertEqual(credit, 500)

	def test_pass_through_charges_never_count_and_their_invoice_has_no_fee(self):
		inv = self.invoice(7000, kind="LAWMA")
		self.assertEqual((self.fee_lines(inv), inv.estavo_tech_fee), ([], 0))
		frappe.db.set_value("Item", "Estate Ops Test Item", "estavo_fee_basis", 0)  # a charge set not to count
		self.assertEqual(self.fee_lines(self.invoice(10000)), [])

	def test_a_company_paid_estate_has_no_fee(self):
		self.terms = None
		inv = self.invoice(10000)
		self.assertEqual((self.fee_lines(inv), inv.grand_total), ([], 10000))


class TestFixedFee(TechFeeBase):
	terms = FIXED

	def test_a_fixed_fee_per_invoice(self):
		inv = self.invoice(10000)
		self.assertEqual((inv.estavo_tech_fee, inv.grand_total), (500, 10500))


class TestFeeFirst(TechFeeBase):
	def test_part_payments_settle_the_fee_first(self):
		inv = self.invoice(10000)  # fee 500
		self.assertEqual(tech_fee.fee_in_allocation([{"invoice": inv.name, "amount": 300}]), 300)
		self.assertEqual(tech_fee.fee_in_allocation([{"invoice": inv.name, "amount": 2000}]), 500)
		pay_invoice(inv, 300)
		self.assertEqual((tech_fee.settled(inv.name), tech_fee.outstanding_fee(inv.name)), (300, 200))
		self.assertEqual(tech_fee.fee_in_allocation([{"invoice": inv.name, "amount": 2000}]), 200)
		pay_invoice(frappe.get_doc("Sales Invoice", inv.name), 1000)
		self.assertEqual(tech_fee.outstanding_fee(inv.name), 0)

	def test_offline_fees_are_owed_on_the_monthly_statement(self):
		from estate_ops.estate_ops.report.technology_service_fee_statement import technology_service_fee_statement as report

		inv = self.invoice(10000)
		pay_invoice(inv, 10500)  # cash recorded by staff: outside the gateway
		_columns, data, _m, _c, summary = report.execute({"month": today(), "company": COMPANY})
		rows = [r for r in data if r["invoice"] == inv.name]
		self.assertEqual([(r["owed"], r["collected"]) for r in rows], [(500, 0)])
		self.assertEqual(summary[1]["value"], sum(r["owed"] for r in data))


class TestGatewayLegs(TechFeeBase):
	def test_paystacks_split_clears_the_payable(self):
		from estate_ops.payments import accounting

		tech_fee.ensure_setup(COMPANY)
		txn = frappe._dict(name="GT-X", paystack_fee=150.0, flexsource_fee=500.0, payment_entry="PE-X", fees_journal=None,
			gateway_account="GW", company=COMPANY, our_ref="TFE-1")
		captured = {}

		class FakeJE:
			def __init__(self, doc):
				captured.update(doc)
				self.name = "JE-X"
				self.flags = frappe._dict()

			def insert(self):
				return self

			def submit(self):
				return self

		with patch.object(frappe, "get_doc", side_effect=lambda *a, **kw: txn if a and a[0] == "Gateway Transaction" else FakeJE(a[0])), \
				patch.object(accounting, "clearing_account", return_value="Paystack Clearing - TFE"), \
				patch.object(frappe.db, "set_value"):
			accounting.book_shares("GT-X")
		abbr = frappe.db.get_value("Company", COMPANY, "abbr")
		debits = {a["account"]: a.get("debit_in_account_currency") for a in captured["accounts"] if a.get("debit_in_account_currency")}
		self.assertEqual(debits[f"{tech_fee.PAYABLE} - {abbr}"], 500)
		self.assertEqual([a["credit_in_account_currency"] for a in captured["accounts"] if a.get("credit_in_account_currency")], [650])


class TestUnpaidFee(TechFeeBase):
	def setUp(self):
		super().setUp()
		self.contact = make_contact("Fee Resident")
		self.contact.append("links", {"link_doctype": "Customer", "link_name": self.customer.name})
		self.contact.save(ignore_permissions=True)

	def test_an_overdue_fee_stops_notices_but_not_access_code_ones_and_paying_restores_them(self):
		from estate_ops.whatsapp import notify

		inv = self.invoice(10000, due=add_days(today(), -20))  # due 20 days ago, 14 allowed
		self.assertTrue(tech_fee.contact_restricted(self.contact.name))
		with patch.object(notify, "_log") as log, patch.object(notify, "enabled", return_value=True):
			notify.send("payment_reminder", COMPANY, self.contact.name, [], auto=False)
		self.assertIn(tech_fee.UNPAID, [c.args[5] for c in log.call_args_list if len(c.args) > 5])
		self.assertIn("visitor_pass_used", tech_fee.KEPT_NOTICES)
		pay_invoice(inv, 500)  # the fee only: settled first
		self.assertFalse(tech_fee.contact_restricted(self.contact.name))

	def test_a_fee_within_its_days_restricts_nothing(self):
		self.invoice(10000, due=add_days(today(), -5))
		self.assertFalse(tech_fee.contact_restricted(self.contact.name))

	def test_self_service_is_paused_but_paying_and_access_codes_stay(self):
		self.invoice(10000, due=add_days(today(), -20))
		user = frappe.get_doc({"doctype": "User", "email": f"fee.{frappe.generate_hash(length=6)}@example.com", "first_name": "Fee",
			"user_type": "Website User", "send_welcome_email": 0}).insert(ignore_permissions=True)
		frappe.db.set_value("Contact", self.contact.name, "user", user.name)

		def visit(path):
			frappe.local.request = frappe._dict(path=path)
			try:
				tech_fee.before_request()
				return "open"
			except frappe.Redirect:
				return frappe.local.flags.redirect_location
			except frappe.PermissionError:
				return "refused"
			finally:
				frappe.local.request = None

		frappe.set_user(user.name)
		try:
			self.assertEqual(visit("/my-estate/household"), "/my-estate/pay?fee=unpaid")
			self.assertEqual(visit("/api/method/estate_ops.portal.issuelink.submit"), "refused")
			for path in ("/my-estate/pay", "/my-estate/invoices", "/my-estate/access-codes", "/api/method/estate_ops.payments.portal.start",
					"/api/method/estate_ops.access.service.create_code"):
				self.assertEqual(visit(path), "open", path)
		finally:
			frappe.set_user("Administrator")
