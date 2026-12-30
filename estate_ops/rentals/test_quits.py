"""Rent module R5a: quit notices (rent spec 10): the notice period, the warning, serving, the gate, the rent that stops at the quit date, reminders, holding over, the arrears alert."""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, flt, getdate, today

from estate_ops.rentals import invoicing, notice_gate, occupancy, quit_page, quits, reviews, schedule
from estate_ops.rentals.test_invoicing import InvoiceBase
from estate_ops.utils.estate_test_fixtures import set_estate_setting


class QuitBase(InvoiceBase):
	def setUp(self):
		super().setUp()
		self.doc = self.monthly()
		p = patch.object(quits.secrets, "token_urlsafe", return_value="quit-" + frappe.generate_hash(length=10))
		self.token = p.start().return_value
		self.addCleanup(p.stop)
		self.sent = []
		p = patch.object(reviews, "deliver_code", side_effect=lambda review, code: self.sent.append(code))
		p.start()
		self.addCleanup(p.stop)

	def draft(self, **kw):
		kw.setdefault("reason", "The landlord needs the unit")
		return quits.create(self.doc.name, **kw)

	def served(self, **kw):
		name = self.draft(**kw)["name"]
		with patch.object(quits, "_tell_renter"):
			quits.serve(name)
		return name

	def status(self, name):
		return frappe.db.get_value("Quit Notice", name, "status")

	def lease_status(self):
		return frappe.db.get_value("Lease", self.doc.name, "status")


class TestThePeriodAndTheDate(QuitBase):
	def test_the_defaults_follow_the_rent_frequency(self):
		for freq, months in (("Monthly", 1), ("Quarterly", 3), ("Half-yearly", 3), ("Yearly", 6)):
			with self.subTest(freq=freq):
				lease = frappe.get_doc("Lease", self.doc.name)
				lease.rent_frequency = freq
				self.assertEqual(quits.period(lease)[0], months)

	def test_the_estate_setting_beats_the_default_and_the_leases_own_period_beats_both(self):
		set_estate_setting(self, self.company, quit_notice_months_monthly=2)
		lease = frappe.get_doc("Lease", self.doc.name)
		self.assertEqual(quits.period(lease), (2, "the estate's setting for monthly rent"))
		lease.quit_notice_months = 5
		self.assertEqual(quits.period(lease), (5, "the lease's agreement"))

	def test_the_date_left_out_is_the_earliest_and_an_earlier_one_is_warned_about_not_blocked(self):
		out = self.draft()
		doc = frappe.get_doc("Quit Notice", out["name"])
		self.assertEqual((getdate(doc.quit_date), out["warning"], doc.short_notice), (getdate(add_months(today(), 1)), "", 0))
		doc.db_set("status", "Withdrawn")
		out = self.draft(quit_date=str(add_days(today(), 10)))
		self.assertIn("shorter", out["warning"])
		self.assertEqual(frappe.db.get_value("Quit Notice", out["name"], "short_notice"), 1)

	def test_only_one_notice_at_a_time_and_a_reason_is_needed(self):
		self.draft()
		with self.assertRaisesRegex(frappe.ValidationError, "not finished"):
			self.draft()
		with self.assertRaises(frappe.ValidationError):
			quits.create(self.doc.name, "x")


class TestServing(QuitBase):
	def test_serving_makes_the_pdf_and_puts_the_lease_on_notice(self):
		name = self.served()
		doc = frappe.get_doc("Quit Notice", name)
		self.assertEqual((doc.status, str(doc.served_on), self.lease_status()), ("Served", today(), "Notice served"))
		self.assertTrue(doc.notice_file.endswith(".pdf"))

	def test_no_rent_period_begins_after_the_quit_date_and_withdrawing_brings_them_back(self):
		before = len([r for r in self.rows(self.doc) if r.status != "Stopped"])
		name = self.served(quit_date=str(add_months(today(), 3)))
		live = [r for r in self.rows(self.doc) if r.status != "Stopped"]
		self.assertLess(len(live), before)
		self.assertTrue(all(getdate(r.period_start) <= getdate(add_months(today(), 3)) for r in live))
		quits.withdraw(name, "the landlord changed his mind")
		self.assertEqual((len([r for r in self.rows(self.doc) if r.status != "Stopped"]), self.lease_status()), (before, "Active"))
		self.assertEqual(self.status(name), "Withdrawn")

	def test_a_period_that_is_already_invoiced_is_never_stopped(self):
		invoicing.daily(self.company)
		invoiced = [r.name for r in self.rows(self.doc) if r.invoice]
		self.served(quit_date=str(add_months(today(), 2)))
		self.assertTrue(all(frappe.db.get_value("Rent Schedule", n, "status") != "Stopped" for n in invoiced))

	def test_a_renters_own_notice_is_recorded_acknowledged_and_warned_when_short(self):
		with patch.object(frappe, "sendmail"):
			out = quits.record_renter_notice(self.doc.name, str(add_days(today(), 10)), today(), "moving abroad")
		doc = frappe.get_doc("Quit Notice", out["name"])
		self.assertEqual((doc.given_by, doc.status, doc.short_notice, self.lease_status()), ("Renter", "Served", 1, "Notice served"))
		self.assertIn("shorter", out["warning"])
		self.assertTrue(doc.notice_file)

	def test_service_by_hand_needs_a_scan(self):
		name = self.served()
		with self.assertRaises(frappe.ValidationError):
			quits.record_service(name, "By hand", today(), "")
		quits.record_service(name, "By hand", today(), "/private/files/served.pdf")
		self.assertEqual(frappe.db.get_value("Quit Notice", name, "served_how"), "By hand")


class TestTheGate(QuitBase):
	def proof(self, name):
		p = patch.object(notice_gate, "read_cookie", return_value=notice_gate.proof(frappe.get_doc("Quit Notice", name)))
		p.start()
		self.addCleanup(p.stop)

	def post(self, action, **kw):
		with patch.object(frappe, "form_dict", frappe._dict()):
			quit_page.act(self.token, action, **kw)
		return quit_page.take_flash(self.token)

	def test_a_bare_visit_records_nothing_and_shows_no_notice(self):
		name = self.served()
		for _ in range(3):
			page = quit_page.state(self.token)
		self.assertEqual(page["stage"], "gate")
		self.assertNotIn("quit_date", page)
		self.assertEqual(frappe.db.get_value("Quit Notice", name, ["opened_on", "open_count"]), (None, 0))
		self.assertEqual(quit_page.state("nonsense"), {"ok": False})

	def test_the_code_confirms_and_acknowledging_needs_it(self):
		name = self.served()
		self.assertIn("View the notice first", self.post("acknowledge") or "")
		self.assertEqual(self.status(name), "Served")
		self.post("view")
		self.post("verify", code=self.sent[0])
		self.assertTrue(frappe.db.get_value("Quit Notice", name, "opened_on"))
		self.proof(name)
		self.assertTrue(quit_page.state(self.token)["open"])
		self.assertIsNone(self.post("acknowledge", note="received"))
		self.assertEqual(self.status(name), "Acknowledged")


class TestTheDailyJob(QuitBase):
	def test_a_reminder_goes_once_at_the_nearest_threshold_not_every_day(self):
		name = self.served(quit_date=str(add_days(today(), 5)))  # inside the 7-day window already
		with patch.object(quits, "_remind") as reminded:
			quits.daily(self.company)
			quits.daily(self.company)
		self.assertEqual(reminded.call_count, 1)
		row = frappe.db.get_value("Quit Notice", name, ["reminded_30_on", "reminded_7_on", "reminded_1_on"], as_dict=True)
		self.assertTrue(row.reminded_30_on and row.reminded_7_on and not row.reminded_1_on)
		frappe.db.set_value("Quit Notice", name, "quit_date", add_days(today(), 1))
		with patch.object(quits, "_remind") as reminded:
			quits.daily(self.company)
		self.assertEqual(reminded.call_count, 1)

	def test_past_the_quit_date_the_notice_is_holding_over_the_unit_shows_it_and_the_office_is_told_once(self):
		name = self.served(quit_date=str(add_days(today(), 5)))
		frappe.db.set_value("Quit Notice", name, "quit_date", add_days(today(), -1))
		with patch.object(reviews, "_alert") as alerted:
			quits.daily(self.company)
			quits.daily(self.company)
		self.assertEqual(self.status(name), "Holding over")
		self.assertEqual(sum(1 for c in alerted.call_args_list if "holding over" in c.args[2]), 1)
		unit = frappe.get_doc("Unit", self.doc.unit)
		self.assertEqual(occupancy.status_of(unit), "Holding over")

	def test_an_unopened_notice_alerts_once_and_a_confirmed_one_does_not(self):
		name = self.served()
		frappe.db.set_value("Quit Notice", name, "served_on", add_days(today(), -4))
		with patch.object(reviews, "_alert"), patch.object(quits, "_tell_renter") as sent, patch.object(quits.secrets, "token_urlsafe", return_value="fresh-quit"):
			first, second = quits.daily(self.company), quits.daily(self.company)
		self.assertEqual((first["unopened"] >= 1, second["unopened"], sent.call_count >= 1), (True, 0, True))


class TestTheArrearsAlert(QuitBase):
	def test_six_months_in_arrears_on_monthly_rent_alerts_once_and_changes_nothing(self):
		with patch.object(quits, "arrears_months", return_value=6.0), patch.object(reviews, "_alert") as alerted:
			first, second = quits.arrears_alerts(self.company), quits.arrears_alerts(self.company)
		self.assertEqual((first >= 1, second), (True, 0))
		self.assertIn("take legal advice", alerted.call_args.args[3])
		self.assertEqual((self.lease_status(), str(frappe.db.get_value("Lease", self.doc.name, "arrears_alert_on"))), ("Active", today()))

	def test_five_months_does_not_alert(self):
		with patch.object(quits, "arrears_months", return_value=5.9), patch.object(reviews, "_alert") as alerted:
			quits.arrears_alerts(self.company)
		self.assertFalse(alerted.called)

	def test_a_quarterly_lease_needs_a_year_and_a_yearly_lease_never_alerts(self):
		frappe.db.set_value("Lease", self.doc.name, "rent_frequency", "Quarterly")
		with patch.object(quits, "arrears_months", return_value=11.0), patch.object(reviews, "_alert") as alerted:
			quits.arrears_alerts(self.company)
		self.assertFalse(alerted.called)
		with patch.object(quits, "arrears_months", return_value=12.0), patch.object(reviews, "_alert") as alerted:
			quits.arrears_alerts(self.company)
		self.assertTrue(alerted.called)
		frappe.db.set_value("Lease", self.doc.name, {"rent_frequency": "Yearly", "arrears_alert_on": None})
		with patch.object(quits, "arrears_months", return_value=99.0), patch.object(reviews, "_alert") as alerted:
			quits.arrears_alerts(self.company)
		self.assertFalse(alerted.called)

	def test_the_months_are_the_unpaid_invoices_already_due_over_the_monthly_rent(self):
		invoicing.daily(self.company)
		first = [r for r in self.rows(self.doc) if r.invoice][0]
		frappe.db.set_value("Rent Schedule", first.name, {"due_date": add_days(today(), -5), "status": "Invoiced"})
		self.assertAlmostEqual(quits.arrears_months(frappe.get_doc("Lease", self.doc.name)), flt(frappe.db.get_value("Sales Invoice", first.invoice, "outstanding_amount")) / 250000.0, places=3)
