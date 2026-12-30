"""Rent module R6c: the owner statement (their share of rent invoiced, received online or offline, handed over, still held, deposits) and the renter's own tenancy view."""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from estate_ops.rentals import held, invoicing, statements
from estate_ops.rentals.test_held import HeldMixin
from estate_ops.rentals.test_invoicing import InvoiceBase


class TestOwnerStatement(HeldMixin, InvoiceBase):
	def setUp(self):
		super().setUp()
		frappe.db.set_value("Lease", self.lease_doc.name, "deposit_amount", 100000)
		self.start, self.end = add_days(today(), -30), add_days(today(), 30)

	def stmt(self, owner):
		return statements.statement(owner, self.start, self.end)

	def test_invoiced_and_offline_received_are_each_owners_share_and_held_is_what_is_left(self):
		self.pay()  # 250,000 offline cash
		a, b = self.stmt(self.owners[0]), self.stmt(self.owners[1])
		self.assertEqual((a["totals"]["invoiced"], a["totals"]["received_offline"], a["totals"]["held"]), (150000.0, 150000.0, 150000.0))  # 60%
		self.assertEqual((b["totals"]["invoiced"], b["totals"]["received_offline"], b["totals"]["held"]), (100000.0, 100000.0, 100000.0))  # 40%
		self.assertEqual(a["buildings"][0]["deposits"], 100000.0)

	def test_a_handover_moves_money_from_held_to_handed_over(self):
		self.pay()
		held.record_handover(self.company, self.building, self.owners[0], 100000, self.mode)
		t = self.stmt(self.owners[0])["totals"]
		self.assertEqual((t["handed_over"], t["held"]), (100000.0, 50000.0))

	def test_online_rent_is_shown_as_paid_to_the_owners_account_and_never_held(self):
		if not frappe.db.exists("Mode of Payment", "Paystack (Test)"):
			frappe.get_doc({"doctype": "Mode of Payment", "mode_of_payment": "Paystack (Test)", "type": "Bank"}).insert(ignore_permissions=True)
		self.pay(mode="Paystack (Test)")
		t = self.stmt(self.owners[0])["totals"]
		self.assertEqual((t["received_online"], t["received_offline"], t["held"]), (150000.0, 0.0, 0.0))

	def test_an_owner_with_no_building_in_the_period_gets_nothing(self):
		stranger = f"Stranger {frappe.generate_hash(length=5)}"
		frappe.get_doc({"doctype": "Customer", "customer_name": stranger, "customer_type": "Individual"}).insert(ignore_permissions=True)
		self.assertEqual(self.stmt(stranger)["buildings"], [])

	def test_the_pdf_html_has_the_owner_the_period_and_the_fee_note(self):
		self.pay()
		html = statements.statement_html(self.stmt(self.owners[0]))
		self.assertIn("Owner statement", html)
		self.assertNotIn("fee", html.lower())  # no fee line until the client's rent fee terms are set
		self.assertIn("150,000.00", html)

	def test_the_fee_note_appears_only_once_the_rent_fee_terms_are_set(self):
		self.assertEqual(statements.fee_note(), "")
		with patch("estate_ops.licensing.units.terms", return_value=("flow", {"billing_basis": "percent_of_rent", "rent_fee_percent": 4})):
			note = statements.fee_note()
			self.assertIn("4%", note)
			self.assertIn("not deducted from your share", note)
			self.assertIn(note, statements.statement_html(self.stmt(self.owners[0])))
		with patch("estate_ops.licensing.units.terms", return_value=("flow", {"billing_basis": "per_unit", "unit_price": 100})):
			self.assertEqual(statements.fee_note(), "")

	def test_an_owner_opens_only_their_own_statement_and_staff_open_any(self):
		from estate_ops.utils.role_users import make_user

		self.pay()
		frappe.set_user(make_user("Estate Office"))
		self.assertTrue(statements.owner_statement(self.owners[0], str(self.start), str(self.end))["buildings"])
		frappe.set_user(make_user("Resident"))
		with patch.object(statements, "my_customers", return_value={self.owners[1]}):
			self.assertTrue(statements.owner_statement(self.owners[1], str(self.start), str(self.end))["buildings"])
			with self.assertRaises(frappe.PermissionError):
				statements.owner_statement(self.owners[0], str(self.start), str(self.end))


class TestTheRentersView(HeldMixin, InvoiceBase):
	def test_a_renter_sees_only_their_own_lease_with_the_rent_and_the_periods(self):
		with patch.object(statements, "my_customers", return_value={self.renters[0]}):
			rows = statements.tenancies_of()
		self.assertEqual([r["lease"] for r in rows if r["lease"] == self.lease_doc.name], [self.lease_doc.name])
		mine = next(r for r in rows if r["lease"] == self.lease_doc.name)
		self.assertEqual((mine["rent"], mine["frequency"]), (250000.0, "Monthly"))
		self.assertTrue(mine["periods"])
		with patch.object(statements, "my_customers", return_value={self.renters[1]}):
			self.assertEqual([r for r in statements.tenancies_of() if r["lease"] == self.lease_doc.name], [])

	def test_nobody_signed_out_sees_anything(self):
		with patch.object(statements, "my_customers", return_value=set()):
			self.assertEqual(statements.tenancies_of(), [])


class TestThePagesRender(HeldMixin, InvoiceBase):
	def render(self, path):
		from werkzeug.test import EnvironBuilder
		from werkzeug.wrappers import Request

		from frappe.website.serve import get_response

		frappe.local.request = Request(EnvironBuilder(path=path).get_environ())
		frappe.local.form_dict = frappe._dict()
		frappe.local.response = frappe._dict()
		response = get_response(path)
		return response.status_code, response.get_data(as_text=True)

	def test_both_pages_render_for_a_signed_in_person(self):
		from estate_ops.utils.role_users import make_user

		self.pay()
		frappe.set_user(make_user("Resident"))
		with patch.object(statements, "my_customers", return_value={self.owners[0], self.renters[0]}):
			status, body = self.render("/my-estate/owner-statement")
			self.assertEqual(status, 200)
			self.assertIn("Owner statement", body)
			self.assertNotIn("Traceback", body)
			status, body = self.render("/my-estate/tenancy")
			self.assertEqual(status, 200)
			self.assertIn("My tenancy", body)
			self.assertIn("250,000", body)
