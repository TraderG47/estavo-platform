"""Rent module R3b: rent invoices raised by the daily job, one per due period, and the state of each period (rent spec 6)."""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, flt, getdate, today

from estate_ops.payments import sessions
from estate_ops.rentals import invoicing, leases, schedule
from estate_ops.rentals.test_leases import Base
from estate_ops.utils.estate_test_fixtures import set_estate_setting

REAL_WHOLE_TERM = schedule.require_whole_term


class InvoiceBase(Base):
	def setUp(self):
		super().setUp()
		for target in (patch.object(schedule, "require_whole_term", REAL_WHOLE_TERM), patch.object(frappe.db, "commit"), patch.object(frappe, "sendmail")):
			self.started = target.start()
			self.addCleanup(target.stop)
		self.mail = frappe.sendmail
		set_estate_setting(self, self.company, notifications_enabled=1)  # the rental jobs' messages are held while the master switch is off (test_messages.py proves it); these tests look at what they say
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

	def other_unit(self):
		from estate_ops.utils.estate_test_fixtures import make_unit

		return make_unit(self.company, lettable=1)


class TestRentInvoices(InvoiceBase):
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


class TestLateFees(InvoiceBase):
	"""Late fees (rent spec 6): off by default, flat or percent, once or repeated to a cap, their own invoice, never a fee on a fee, waivers through approvals."""

	def overdue(self, **settings):
		from estate_ops.utils.estate_test_fixtures import set_estate_setting

		if settings:
			set_estate_setting(self, self.company, rent_late_fee_enabled=1, **settings)
		doc = self.monthly()
		invoicing.daily(self.company)
		row = self.rows(doc)[0]
		frappe.db.set_value("Lease", doc.name, "grace_days", 3)
		self.since = add_days(row.due_date, 4)  # the first day a fee is owed: due date + 3 grace days + 1
		invoicing.sync_status(self.since, company=self.company)
		self.assertEqual(frappe.db.get_value("Rent Schedule", row.name, "status"), "Overdue")
		return doc, row

	def fees(self, row):
		return frappe.get_all("Sales Invoice", filters={"rent_schedule": row.name, "rent_late_fee": 1}, fields=["name", "grand_total", "docstatus", "customer", "charge_kind"], order_by="creation")

	def test_off_by_default_nothing_is_raised_however_late(self):
		doc, row = self.overdue()
		self.assertEqual(invoicing.raise_late_fees(add_days(self.since, 90), self.company), 0)
		self.assertEqual(self.fees(row), [])

	def test_a_flat_fee_is_its_own_invoice_raised_once_the_day_after_grace_and_not_a_day_earlier(self):
		doc, row = self.overdue(rent_late_fee_type="Flat amount", rent_late_fee_flat=5000)
		self.assertEqual(invoicing.raise_late_fees(add_days(self.since, -1), self.company), 0)
		self.assertEqual(invoicing.raise_late_fees(self.since, self.company), 1)
		fee = self.fees(row)
		self.assertEqual([(f.grand_total, f.customer, f.charge_kind) for f in fee], [(5000.0, self.renters[0], "Rent")])
		self.assertNotEqual(fee[0].name, row.invoice)
		self.assertEqual(frappe.db.get_value("Sales Invoice", row.invoice, "grand_total"), 250000)  # never added to the rent
		self.assertEqual(invoicing.raise_late_fees(add_days(self.since, 40), self.company), 0)  # repeat is off: once

	def test_a_percent_fee_is_of_the_rent_still_owing_and_never_of_a_late_fee(self):
		doc, row = self.overdue(rent_late_fee_type="Percent of the overdue rent", rent_late_fee_percent=2, rent_late_fee_repeat=1, rent_late_fee_max_times=3)
		frappe.db.set_value("Sales Invoice", row.invoice, "outstanding_amount", 100000)
		invoicing.raise_late_fees(self.since, self.company)
		invoicing.raise_late_fees(add_months(self.since, 1), self.company)
		self.assertEqual([f.grand_total for f in self.fees(row)], [2000.0, 2000.0])  # 2% of the 100,000 still owing each time, not of the fee

	def test_repeating_fees_stop_at_the_cap(self):
		doc, row = self.overdue(rent_late_fee_type="Flat amount", rent_late_fee_flat=1000, rent_late_fee_repeat=1, rent_late_fee_max_times=3)
		for months in (0, 1, 2, 3, 6):
			invoicing.raise_late_fees(add_months(self.since, months), self.company)
		self.assertEqual(len(self.fees(row)), 3)

	def test_a_paid_period_gets_no_fee(self):
		doc, row = self.overdue(rent_late_fee_type="Flat amount", rent_late_fee_flat=1000)
		frappe.db.set_value("Sales Invoice", row.invoice, "outstanding_amount", 0)
		invoicing.sync_status(self.since, company=self.company)
		self.assertEqual(invoicing.raise_late_fees(self.since, self.company), 0)

	def test_a_waived_fee_is_cancelled_with_a_reason_and_is_never_raised_again(self):
		doc, row = self.overdue(rent_late_fee_type="Flat amount", rent_late_fee_flat=1000)
		invoicing.raise_late_fees(self.since, self.company)
		fee = self.fees(row)[0].name
		frappe.set_user(self.office_user())
		self.assertEqual(invoicing.waive_late_fee(fee, "Renter was in hospital"), "waived")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Sales Invoice", fee, "docstatus"), 2)
		self.assertTrue(frappe.get_all("Comment", filters={"reference_name": fee, "content": ["like", "%in hospital%"]}))
		self.assertEqual(invoicing.raise_late_fees(add_days(self.since, 5), self.company), 0)

	def office_user(self):
		from estate_ops.utils.role_users import make_user

		return make_user("Finance Office")

	def test_only_the_right_roles_waive_and_a_part_paid_fee_or_a_rent_invoice_cannot_be_waived(self):
		from estate_ops.utils.role_users import make_user

		doc, row = self.overdue(rent_late_fee_type="Flat amount", rent_late_fee_flat=1000)
		invoicing.raise_late_fees(self.since, self.company)
		fee = self.fees(row)[0].name
		frappe.set_user(make_user("Estate Office"))
		with self.assertRaises(frappe.PermissionError):
			invoicing.waive_late_fee(fee, "No reason")
		frappe.set_user(self.office_user())
		with self.assertRaises(frappe.ValidationError):
			invoicing.waive_late_fee(fee, " ")
		with self.assertRaises(frappe.ValidationError):
			invoicing.waive_late_fee(row.invoice, "This is the rent")
		frappe.db.set_value("Sales Invoice", fee, "outstanding_amount", 400)
		with self.assertRaises(frappe.ValidationError):
			invoicing.waive_late_fee(fee, "Part paid")

	def test_above_the_waiver_threshold_the_waiver_waits_for_the_president(self):
		from estate_ops import approvals

		doc, row = self.overdue(rent_late_fee_type="Flat amount", rent_late_fee_flat=1000)
		invoicing.raise_late_fees(self.since, self.company)
		fee = self.fees(row)[0].name
		frappe.set_user(self.office_user())
		frappe.flags.estavo_test_approvals = True
		self.addCleanup(setattr, frappe.flags, "estavo_test_approvals", False)
		with self.assertRaises(approvals.SentForApproval):
			invoicing.waive_late_fee(fee, "Goodwill")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Sales Invoice", fee, "docstatus"), 1)  # nothing happened until it is approved
		self.assertTrue(frappe.db.exists("Approval Request", {"reference_name": fee, "kind": approvals.WAIVER, "status": "Pending"}))
