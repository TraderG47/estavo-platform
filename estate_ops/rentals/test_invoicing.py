"""Rent module R3b: rent invoices raised by the daily job, one per due period, and the state of each period (rent spec 6)."""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, flt, getdate, today

from estate_ops.payments import sessions
from estate_ops.rentals import invoicing, leases, schedule
from estate_ops.rentals.test_leases import Base

REAL_WHOLE_TERM = schedule.require_whole_term


class TestRentInvoices(Base):
	def setUp(self):
		super().setUp()
		for target in (patch.object(schedule, "require_whole_term", REAL_WHOLE_TERM), patch.object(frappe.db, "commit"), patch.object(frappe, "sendmail")):
			self.started = target.start()
			self.addCleanup(target.stop)
		self.mail = frappe.sendmail
		invoicing.ensure_rent_item(self.company)  # its first run creates accounts and groups, which commits: do it before any test data exists
		# leases left behind by earlier runs on this shared test site (the fixed company name is reused) must not be invoiced inside these tests
		frappe.db.sql("update `tabLease` set status = 'Ended' where company = %s and status in ('Active', 'Expiring', 'Notice served')", self.company)
		self.before = set(frappe.get_all("Sales Invoice", filters={"charge_kind": "Rent", "company": self.company}, pluck="name"))

	def made(self):
		"""Rent invoices raised during this test."""
		return len(set(frappe.get_all("Sales Invoice", filters={"charge_kind": "Rent", "company": self.company}, pluck="name")) - self.before)

	def monthly(self, start=None, **kw):
		start = start or add_days(today(), -2)
		return self.active(rent_frequency="Monthly", rent_amount=250000, start=start, end=add_days(add_months(start, 12), -1), **kw)

	def rows(self, lease):
		return schedule.rows_of(lease.name)

	def test_the_first_period_is_invoiced_once_with_one_rent_line_to_the_lead_renter(self):
		doc = self.monthly()
		made = [invoicing.invoice_row(n) for n in invoicing.due_rows(company=self.company)]
		self.assertEqual(len([m for m in made if m]), 1)
		first = self.rows(doc)[0]
		self.assertEqual((first.status, bool(first.invoice)), ("Invoiced", True))
		inv = frappe.get_doc("Sales Invoice", first.invoice)
		self.assertEqual((inv.customer, inv.charge_kind, inv.rent_schedule, inv.unit, inv.docstatus), (self.renters[0], "Rent", first.name, self.unit.name, 1))
		self.assertEqual(len(inv.items), 1)  # rent only: no estate fee or VAT line on a renter's invoice
		self.assertEqual((inv.items[0].item_code, flt(inv.grand_total)), ("Rent", 250000.0))
		self.assertEqual(frappe.db.get_value("Account", inv.items[0].income_account, "root_type"), "Liability")  # the owners' money, not the estate's income

	def test_a_second_run_invoices_nothing_again(self):
		self.monthly()
		invoicing.daily(self.company)
		count = self.made()
		invoicing.daily(self.company)
		invoicing.daily(self.company)
		self.assertEqual(self.made(), count)

	def test_a_period_is_invoiced_only_once_its_lead_days_have_come(self):
		doc = self.monthly(start=add_days(today(), 20))  # monthly lead is 7 days: due in 20, so not yet
		self.assertEqual(invoicing.due_rows(company=self.company), [])
		self.assertEqual(invoicing.due_rows(add_days(today(), 13), company=self.company), [self.rows(doc)[0].name])
		self.assertEqual(self.rows(doc)[0].status, "Scheduled")

	def test_one_period_at_a_time_never_a_year_ahead(self):
		doc = self.monthly(start=add_days(today(), -2))
		invoicing.daily(self.company)
		self.assertEqual(self.made(), 1)
		self.assertEqual([r.status for r in self.rows(doc)].count("Scheduled"), 11)

	def test_a_lease_that_is_not_live_or_an_estate_with_rentals_off_is_not_invoiced(self):
		doc = self.monthly()
		frappe.db.set_value("Lease", doc.name, "status", "Ended")
		self.assertEqual(invoicing.due_rows(company=self.company), [])
		frappe.db.set_value("Lease", doc.name, "status", "Active")
		with patch.object(invoicing.owners, "enabled", return_value=False):
			self.assertIsNone(invoicing.invoice_row(self.rows(doc)[0].name))
		self.assertEqual(self.made(), 0)

	def test_one_failing_row_does_not_stop_the_others_and_is_logged(self):
		first = self.monthly()
		second = self.active(rent_frequency="Monthly", rent_amount=100000, start=add_days(today(), -2), end=add_days(add_months(add_days(today(), -2), 12), -1),
		                     unit=self.other_unit(), renters=self.renters[1:])
		real = invoicing.invoice_row
		calls = []

		def flaky(name):
			calls.append(name)
			if len(calls) == 1:
				raise frappe.ValidationError("boom")
			return real(name)

		with patch.object(invoicing, "invoice_row", flaky), patch("frappe.log_error") as logged:
			invoicing.daily(self.company)
		self.assertEqual(len(calls), 2)
		self.assertTrue(logged.called)
		self.assertEqual(self.made(), 1)
		self.assertTrue(first and second)

	def other_unit(self):
		from estate_ops.utils.estate_test_fixtures import make_unit

		return make_unit(self.company, lettable=1)

	def test_the_period_follows_its_invoice(self):
		doc = self.monthly()
		invoicing.daily(self.company)
		row = self.rows(doc)[0]
		grace = frappe.db.get_value("Lease", doc.name, "grace_days") or 0
		due = getdate(row.due_date)
		self.assertEqual(frappe.db.get_value("Rent Schedule", row.name, "status"), "Invoiced")
		frappe.db.set_value("Sales Invoice", row.invoice, "outstanding_amount", 100000)
		invoicing.sync_status(company=self.company)
		self.assertEqual(frappe.db.get_value("Rent Schedule", row.name, "status"), "Part paid")
		frappe.db.set_value("Sales Invoice", row.invoice, "outstanding_amount", 0)
		invoicing.sync_status(company=self.company)
		self.assertEqual(frappe.db.get_value("Rent Schedule", row.name, "status"), "Paid")
		frappe.db.set_value("Sales Invoice", row.invoice, "outstanding_amount", 250000)
		invoicing.sync_status(add_days(due, grace), company=self.company)  # the last day of grace: not overdue yet
		self.assertEqual(frappe.db.get_value("Rent Schedule", row.name, "status"), "Invoiced")
		invoicing.sync_status(add_days(due, grace + 1), company=self.company)
		self.assertEqual(frappe.db.get_value("Rent Schedule", row.name, "status"), "Overdue")

	def test_a_cancelled_invoice_stops_its_row_instead_of_being_raised_again(self):
		doc = self.monthly()
		invoicing.daily(self.company)
		row = self.rows(doc)[0]
		frappe.db.set_value("Sales Invoice", row.invoice, "docstatus", 2)
		invoicing.sync_status(company=self.company)
		invoicing.daily(self.company)
		self.assertEqual(frappe.db.get_value("Rent Schedule", row.name, "status"), "Stopped")
		self.assertEqual(frappe.db.count("Sales Invoice", {"charge_kind": "Rent", "rent_schedule": row.name}), 1)

	def test_rent_is_never_in_the_estates_own_pay_amount_or_pay_screen(self):
		doc = self.monthly()
		invoicing.daily(self.company)
		self.assertTrue(self.made())
		unit = doc.unit
		self.assertEqual([r for r in sessions.open_invoices(self.renters[0], unit) if r.charge_kind == "Rent"], [])
		from estate_ops.portal import pages

		screen = pages.pay_screen(self.renters[0])
		self.assertEqual(screen["owed"], 0)
		self.assertEqual(screen["invoices"], [])

	def test_the_renter_is_told_by_e_mail_when_they_have_an_address(self):
		frappe.db.set_value("Customer", self.renters[0], "email_id", "renter@example.invalid")
		self.monthly()
		invoicing.daily(self.company)
		self.assertTrue(frappe.sendmail.called)
		self.assertEqual(frappe.sendmail.call_args.kwargs["recipients"], ["renter@example.invalid"])
		self.assertNotIn("http", frappe.sendmail.call_args.kwargs["message"])  # no pay link until online rent payment exists (R3c)
