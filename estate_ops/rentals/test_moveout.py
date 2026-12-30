"""Rent module R5b: a renter moves out: the lease ends, the unit is vacant, the settlement statement (rent, late fees, levies, deposit, deductions, net) and how it was settled."""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, flt, getdate, today

from estate_ops.rentals import invoicing, moveout, occupancy, quits, reviews
from estate_ops.rentals.test_invoicing import InvoiceBase


class MoveBase(InvoiceBase):
	def setUp(self):
		super().setUp()
		self.doc = self.monthly()
		frappe.db.set_value("Lease", self.doc.name, {"deposit_amount": 100000, "deposit_held_by": "The landlord"})

	def invoiced(self):
		invoicing.daily(self.company)
		return [r for r in self.rows(self.doc) if r.invoice]

	def lease_status(self):
		return frappe.db.get_value("Lease", self.doc.name, "status")


class TestRecording(MoveBase):
	def test_recording_ends_the_lease_makes_the_statement_and_the_unit_is_vacant(self):
		self.invoiced()  # one rent invoice of 250,000 is owed
		name = moveout.record(self.doc.name, today(), "Walls repainted needed", 1, "Two sets")
		doc = frappe.get_doc("Lease Move Out", name)
		self.assertEqual((self.lease_status(), doc.status, flt(doc.outstanding_rent), flt(doc.deposit_held), flt(doc.net_amount)), ("Ended", "Recorded", 250000.0, 100000.0, 150000.0))
		self.assertEqual(occupancy.status_of(frappe.get_doc("Unit", self.doc.unit)), "Vacant")
		self.assertTrue(frappe.db.exists("Lease Change Log", {"lease": self.doc.name, "field": "Move-out"}))

	def test_rent_periods_after_the_move_out_are_stopped_and_invoiced_ones_are_not(self):
		invoiced = [r.name for r in self.invoiced()]
		moveout.record(self.doc.name, today())
		rows = self.rows(self.doc)
		self.assertTrue(all(r.status == "Stopped" for r in rows if getdate(r.period_start) > getdate(today()) and not r.invoice))
		self.assertTrue(all(frappe.db.get_value("Rent Schedule", n, "status") != "Stopped" for n in invoiced))

	def test_a_running_quit_notice_is_completed(self):
		with patch.object(quits, "_tell_renter"):
			notice = quits.create(self.doc.name, "Landlord needs the unit")["name"]
			quits.serve(notice)
		moveout.record(self.doc.name, today())
		self.assertEqual(frappe.db.get_value("Quit Notice", notice, "status"), "Completed")

	def test_the_rules(self):
		with self.assertRaisesRegex(frappe.ValidationError, "future"):
			moveout.record(self.doc.name, str(add_days(today(), 3)))
		with self.assertRaisesRegex(frappe.ValidationError, "before the lease"):
			moveout.record(self.doc.name, str(add_days(self.doc.start_date, -1)))
		moveout.record(self.doc.name, today())
		with self.assertRaises(frappe.ValidationError):
			moveout.record(self.doc.name, today())


class TestTheStatement(MoveBase):
	def test_late_fees_and_levies_are_counted_apart_from_rent(self):
		self.invoiced()
		from estate_ops.utils.estate_test_fixtures import make_invoice

		fee = make_invoice(self.company, self.renters[0], self.unit.name, add_days(today(), -3), 5000, kind="Rent")
		frappe.db.set_value("Sales Invoice", fee.name, "rent_late_fee", 1)  # marks it as a late fee
		make_invoice(self.company, self.renters[0], self.unit.name, add_days(today(), -3), 7000, kind="Estate")
		figures = moveout.outstanding(frappe.get_doc("Lease", self.doc.name))
		self.assertEqual((figures["outstanding_rent"], figures["outstanding_late_fees"], figures["outstanding_levies"]), (250000.0, 5000.0, 7000.0))

	def test_deductions_change_the_net_and_are_checked(self):
		name = moveout.record(self.doc.name, today())
		self.assertEqual(flt(frappe.db.get_value("Lease Move Out", name, "net_amount")), -100000.0)  # nothing owed, the whole deposit refundable
		out = moveout.set_deductions(name, '[{"description": "Broken window", "amount": 30000}, {"description": "Unpaid electricity", "amount": 12000.5}]')
		self.assertEqual((flt(out.deductions_total), flt(out.net_amount)), (42000.5, -57999.5))
		for bad in ('[{"description": "", "amount": 5}]', '[{"description": "x", "amount": 0}]'):
			with self.assertRaises(frappe.ValidationError):
				moveout.set_deductions(name, bad)

	def test_a_deposit_that_does_not_cover_it_leaves_the_renter_owing(self):
		self.invoiced()
		name = moveout.record(self.doc.name, today())
		out = moveout.set_deductions(name, '[{"description": "Repairs", "amount": 50000}]')
		self.assertEqual(flt(out.net_amount), 200000.0)  # 250,000 rent + 50,000 repairs - 100,000 deposit

	def test_the_statement_pdf_is_made_and_says_who_owes_whom(self):
		name = moveout.record(self.doc.name, today())
		html = moveout.statement_html(frappe.get_doc("Lease Move Out", name))
		self.assertIn("refundable to the renter", html)
		self.assertTrue(moveout.statement_pdf(name).endswith(".pdf"))


class TestSettling(MoveBase):
	def test_settling_needs_a_how_and_freezes_the_statement(self):
		name = moveout.record(self.doc.name, today())
		with self.assertRaises(frappe.ValidationError):
			moveout.settle(name, "x")
		self.assertEqual(moveout.settle(name, "Deposit refunded by transfer by the landlord on the day"), "Settled")
		doc = frappe.get_doc("Lease Move Out", name)
		self.assertEqual((doc.status, str(doc.settled_on), doc.settled_by), ("Settled", today(), "Administrator"))
		for call in (lambda: moveout.set_deductions(name, "[]"), lambda: moveout.refresh_statement(name), lambda: moveout.settle(name, "again and again")):
			with self.assertRaises(frappe.ValidationError):
				call()
