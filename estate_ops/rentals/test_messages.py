"""Gabriel 30 Dec: every rental message that a job sends is held by `notifications_enabled`, like all other automatic messages, until Flexsource switches it on for the client.
A held message is not marked sent, so it goes once the switch is on. Messages from one staff or renter action on one account are not held."""
import ast
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, today

from estate_ops.rentals import invoicing, messages, offers, quits, reminders, reviews
from estate_ops.rentals.test_invoicing import InvoiceBase
from estate_ops.utils.estate_test_fixtures import set_estate_setting

RENTALS = Path(__file__).resolve().parent
# The only places a rental module may call frappe.sendmail directly: each is ONE action by a person on one account (never a job), or the gate itself.
DIRECT = {("messages.py", "send"), ("applications.py", "_mail"), ("payee.py", "tell_owner"), ("reviews.py", "deliver_code"), ("quits.py", "record_renter_notice"),
          ("exits.py", "_send"), ("exits.py", "_tell_owner_to_decide"), ("exits.py", "_tell_owner_issued")}


class TestEverySendIsAccountedFor(IntegrationTestCase):  # this one only reads the source
	def test_no_rental_module_sends_mail_except_through_the_gate_or_one_person_acting(self):
		found = set()
		for path in RENTALS.glob("*.py"):
			if path.name.startswith("test_"):
				continue
			tree = ast.parse(path.read_text())
			for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
				for call in [n for n in ast.walk(fn) if isinstance(n, ast.Call)]:
					f = call.func
					if isinstance(f, ast.Attribute) and f.attr == "sendmail" and isinstance(f.value, ast.Name) and f.value.id == "frappe":
						found.add((path.name, fn.name))
		unknown = {x for x in found if x not in DIRECT}
		self.assertFalse(unknown, f"send these through rentals.messages.send (held while notifications are off), or add them to DIRECT if one person acts on one account: {sorted(unknown)}")


class TestHeldWhileSwitchedOff(InvoiceBase):
	def setUp(self):
		super().setUp()
		frappe.db.set_value("Customer", self.renters[0], "email_id", "renter@estavo.example")
		self.mail.reset_mock()

	def off(self):
		set_estate_setting(self, self.company, notifications_enabled=0)

	def count(self):
		return self.mail.call_count

	def test_the_rent_invoice_email_and_the_whole_daily_job_send_nothing_when_off_and_something_when_on(self):
		self.off()
		self.monthly()
		invoicing.daily(self.company)
		self.assertEqual(self.count(), 0)
		self.assertTrue([r for r in self.rows(frappe.get_doc("Lease", frappe.db.get_value("Lease", {"company": self.company, "status": "Active"}, "name"))) if r.invoice])  # the invoice itself was raised
		set_estate_setting(self, self.company, notifications_enabled=1)
		doc = self.monthly(unit=self.other_unit())
		invoicing.daily(self.company)
		self.assertGreaterEqual(self.count(), 1)

	def test_rent_due_and_overdue_reminders_are_held_and_not_marked_sent(self):
		doc = self.monthly()
		invoicing.daily(self.company)
		row = [r for r in self.rows(doc) if r.invoice][0]
		frappe.db.set_value("Rent Schedule", row.name, {"due_date": add_days(today(), 3), "reminded_days": None})
		self.mail.reset_mock()
		self.off()
		with messages.automatic():
			self.assertEqual(reminders.daily(self.company), {"due": 0, "overdue": 0, "expiring": 0})
		self.assertEqual((self.count(), frappe.db.get_value("Rent Schedule", row.name, "reminded_days")), (0, None))
		set_estate_setting(self, self.company, notifications_enabled=1)
		with messages.automatic():
			self.assertEqual(reminders.daily(self.company)["due"], 1)  # it goes once the switch is on

	def test_quit_notice_reminders_holding_over_and_unopened_alerts_are_held(self):
		doc = self.monthly()
		with patch.object(quits, "_tell_renter"):
			name = quits.create(doc.name, "Landlord needs the unit")["name"]
			quits.serve(name)
		frappe.db.set_value("Quit Notice", name, {"quit_date": add_days(today(), 5), "served_on": add_days(today(), -4)})
		self.off()
		self.mail.reset_mock()
		with patch.object(reviews, "_alert") as alert, messages.automatic():
			quits.daily(self.company)
		self.assertEqual((self.count(), alert.called), (0, False))
		row = frappe.db.get_value("Quit Notice", name, ["reminded_7_on", "unopened_alert_on"], as_dict=True)
		self.assertEqual((row.reminded_7_on, row.unopened_alert_on), (None, None))  # nothing marked, so all of it goes later
		frappe.db.set_value("Quit Notice", name, "quit_date", add_days(today(), -1))
		with patch.object(reviews, "_alert") as alert, messages.automatic():
			quits.daily(self.company)
		self.assertEqual(frappe.db.get_value("Quit Notice", name, "status"), "Holding over")  # the state still moves
		self.assertFalse(alert.called)
		self.assertIsNone(frappe.db.get_value("Quit Notice", name, "holding_alert_on"))

	def test_the_arrears_alert_is_held(self):
		self.monthly()
		self.off()
		with patch.object(quits, "arrears_months", return_value=99.0), patch.object(reviews, "_alert") as alert, messages.automatic():
			self.assertEqual(quits.arrears_alerts(self.company), 0)
		self.assertFalse(alert.called)

	def test_review_and_offer_job_alerts_are_held_but_the_dates_still_move(self):
		doc = self.monthly()
		set_estate_setting(self, self.company, notifications_enabled=1, rent_review_notice_months_monthly=0)
		with patch.object(reviews, "_tell_renter"), patch.object(offers, "_tell_renter"):
			review = reviews.create(doc.name, reason="Market rent", percent=10)
			reviews.serve(review)
			offer = offers.create(doc.name, str(add_days(add_months(add_days(doc.end_date, 1), 12), -1)))
			offers.serve(offer)
		frappe.db.set_value("Rent Review", review, "notice_date", add_days(today(), -5))
		frappe.db.set_value("Renewal Offer", offer, {"offered_on": add_days(today(), -5), "valid_until": add_days(today(), -1)})
		self.off()
		self.mail.reset_mock()
		with patch.object(reviews, "_alert") as alert, messages.automatic():
			reviews.daily(self.company)
			offers.daily(self.company)
		self.assertFalse(alert.called)
		self.assertEqual(frappe.db.get_value("Renewal Offer", offer, "status"), "Lapsed")  # it lapses on its date regardless
		set_estate_setting(self, self.company, notifications_enabled=1)
		with patch.object(reviews, "_alert") as alert, messages.automatic():
			offers.daily(self.company)
		self.assertTrue(alert.called)  # the lapse alert follows once the switch is on

	def test_a_staff_action_on_one_account_is_never_held(self):
		doc = self.monthly()
		self.off()
		self.mail.reset_mock()
		with patch.object(frappe, "sendmail") as sent:
			quits.record_renter_notice(doc.name, str(add_months(today(), 2)), today())
		self.assertTrue(sent.called)  # a person acting on one account: not held (spec 9a)
