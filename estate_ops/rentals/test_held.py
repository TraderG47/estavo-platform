"""Q66: rent held for owners (collected offline, handed over, still held) and the Finance Office's handover record."""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from estate_ops.rentals import held, invoicing
from estate_ops.rentals.test_invoicing import InvoiceBase


class HeldMixin:
	"""The owners, the cash mode and a paid-for lease that the held tests and the owner statement tests share."""

	def setUp(self):
		super().setUp()
		self.building = self.unit.building
		self.owners = []
		for n in ("Owner A", "Owner B"):
			name = f"{n} {frappe.generate_hash(length=5)}"
			frappe.get_doc({"doctype": "Customer", "customer_name": name, "customer_type": "Individual"}).insert(ignore_permissions=True)
			self.owners.append(name)
		b = frappe.get_doc("Building", self.building)
		b.append("owners", {"owner_party": self.owners[0], "share_percent": 60, "role": "primary", "start_date": add_days(today(), -400)})
		b.append("owners", {"owner_party": self.owners[1], "share_percent": 40, "role": "co-owner", "start_date": add_days(today(), -400)})
		b.save(ignore_permissions=True)
		cash = frappe.db.get_value("Account", {"company": self.company, "account_type": "Cash", "is_group": 0}, "name")
		self.assertTrue(cash, "the test company has a cash account")
		self.mode = "Rent Test Cash"
		if not frappe.db.exists("Mode of Payment", self.mode):
			frappe.get_doc({"doctype": "Mode of Payment", "mode_of_payment": self.mode, "type": "Cash", "accounts": [{"company": self.company, "default_account": cash}]}).insert(ignore_permissions=True)
		elif not frappe.db.exists("Mode of Payment Account", {"parent": self.mode, "company": self.company}):
			frappe.get_doc("Mode of Payment", self.mode).append("accounts", {"company": self.company, "default_account": cash})
			frappe.get_doc("Mode of Payment", self.mode).save(ignore_permissions=True)
		self.lease_doc = self.monthly()
		invoicing.daily(self.company)
		self.invoice = self.rows(self.lease_doc)[0].invoice

	def pay(self, amount=None, mode=None):
		from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

		pe = get_payment_entry("Sales Invoice", self.invoice)
		pe.mode_of_payment = mode or self.mode
		if amount:
			pe.paid_amount = pe.received_amount = amount
			pe.references[0].allocated_amount = amount
		pe.reference_no, pe.reference_date = "TEST-OFFLINE", today()
		pe.insert(ignore_permissions=True)
		pe.submit()
		return pe

	def mine(self):
		return {r["owner"]: r for r in held.held(self.company, self.building)}


class TestRentHeld(HeldMixin, InvoiceBase):
	def test_offline_rent_is_held_for_the_owners_by_share(self):
		self.pay()
		rows = self.mine()
		self.assertEqual((rows[self.owners[0]]["held"], rows[self.owners[1]]["held"]), (150000.0, 100000.0))  # 60% / 40% of 250,000

	def test_online_rent_is_never_held(self):
		self.pay(mode="Paystack (Test)") if frappe.db.exists("Mode of Payment", "Paystack (Test)") else self.skipTest("no Paystack mode on this site")
		self.assertEqual(self.mine(), {})

	def test_a_handover_lowers_what_is_held_and_posts_to_the_liability(self):
		self.pay()
		name = held.record_handover(self.company, self.building, self.owners[0], 100000, self.mode, note="cash")
		self.assertEqual(self.mine()[self.owners[0]]["held"], 50000.0)
		je = frappe.get_doc("Journal Entry", frappe.db.get_value("Rent Handover", name, "journal_entry"))
		debit = [a for a in je.accounts if a.debit_in_account_currency]
		self.assertEqual((debit[0].account, debit[0].debit_in_account_currency), (invoicing.ensure_rent_item(self.company), 100000))

	def test_more_than_is_held_is_refused(self):
		self.pay()
		with self.assertRaises(frappe.ValidationError):
			held.record_handover(self.company, self.building, self.owners[1], 100000.01, self.mode)
		with self.assertRaises(frappe.ValidationError):
			held.record_handover(self.company, self.building, self.owners[1], 0, self.mode)

	def test_a_reversal_puts_it_back_once(self):
		self.pay()
		name = held.record_handover(self.company, self.building, self.owners[0], 150000, self.mode)
		self.assertEqual(self.mine()[self.owners[0]]["held"], 0)
		held.reverse_handover(name, "typo")
		self.assertEqual(self.mine()[self.owners[0]]["held"], 150000.0)
		with self.assertRaises(frappe.ValidationError):
			held.reverse_handover(name)

	def test_a_handover_is_not_edited_or_deleted(self):
		self.pay()
		doc = frappe.get_doc("Rent Handover", held.record_handover(self.company, self.building, self.owners[0], 1000, self.mode))
		doc.amount = 2000
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			doc.delete()

	def test_the_report_lists_only_owners_with_something_held(self):
		from estate_ops.estate_ops.report.rent_held_for_owners.rent_held_for_owners import execute

		self.pay()
		held.record_handover(self.company, self.building, self.owners[1], 100000, self.mode)
		_cols, rows = execute({"company": self.company, "building": self.building})
		self.assertEqual([r["owner"] for r in rows], [self.owners[0]])
		_cols, rows = execute({"company": self.company, "building": self.building, "include_settled": 1})
		self.assertEqual(len(rows), 2)

	def test_only_finance_may_record(self):
		from estate_ops.utils.role_users import make_user

		self.pay()
		frappe.set_user(make_user("Estate Office"))
		with self.assertRaises(frappe.PermissionError):
			held.record_handover(self.company, self.building, self.owners[0], 1000, self.mode)
