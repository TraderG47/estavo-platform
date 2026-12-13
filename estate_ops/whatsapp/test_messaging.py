"""The messaging principle (spec 9a): with the master switch OFF, bulk and automated sends are held, one
person's action on one account is sent; a Data Import never sends anything. NS-01 to NS-13."""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from estate_ops.access.test_occupancy_model import _make_invoice
from estate_ops.billing import levy, monthly
from estate_ops.portal import escalation, moveout
from estate_ops.utils.estate_test_fixtures import make_contact, set_estate_setting
from estate_ops.whatsapp import notify
from estate_ops.whatsapp.test_notification_rules import TMPL, RulesBase, _payment_for

ENQUEUE = frappe.enqueue


def run_now(method, **kwargs):
	"""Run notification jobs at once, as the worker would."""
	if method == "estate_ops.whatsapp.notify.run_queued":
		return notify.run_queued(kwargs["task"], kwargs["bulk_run"], kwargs["payload"])
	return None


class MessagingBase(RulesBase):
	def setUp(self):
		super().setUp()
		set_estate_setting(self, self.company, notifications_enabled=0)

	def capture(self, action):
		with patch.object(frappe, "enqueue", side_effect=run_now), patch.object(frappe, "sendmail") as mail, patch(TMPL) as tmpl, \
				patch("estate_ops.portal.documents.invoice_pdf_bytes", return_value=b"%PDF"):
			action()
		return [c.args[1] for c in tmpl.call_args_list], mail.call_args_list


class TestSwitchOff(MessagingBase):
	def test_one_invoice_and_one_payment_by_hand_are_sent(self):  # NS-03
		sent, mail = self.capture(lambda: _payment_for(_make_invoice(self.company, self.customer.name)))
		self.assertEqual(sent, ["inv", "rcpt"])
		self.assertTrue(mail)

	def test_a_bulk_run_sends_nothing_and_logs_it(self):  # NS-01
		def action():
			with notify.bulk():
				self.invoice = _make_invoice(self.company, self.customer.name)

		self.assertEqual(self.capture(action), ([], []))
		self.assertTrue(frappe.db.exists("Estate Notification Log", {"reference_name": self.invoice.name, "status": notify.SUPPRESSED}))

	def test_the_bulk_runs_are_marked_as_bulk(self):
		for fn in (monthly.generate_monthly_invoices, levy.run_levy, moveout.remind_landlords):
			self.assertTrue(getattr(fn, "__wrapped__", None), fn.__name__)
		with notify.bulk():
			self.assertTrue(notify.is_bulk())
		self.assertFalse(notify.is_bulk())

	def test_desk_bulk_actions_are_detected(self):  # NS-13
		job = getattr(frappe.local, "job", None)
		form = frappe.local.form_dict
		try:
			frappe.local.job = frappe._dict(method="frappe.desk.doctype.bulk_update.bulk_update._bulk_action")
			self.assertEqual(self.capture(lambda: _make_invoice(self.company, self.customer.name)), ([], []))
			frappe.local.job = job
			frappe.local.form_dict = frappe._dict(cmd="frappe.desk.doctype.bulk_update.bulk_update.submit_cancel_or_update_docs")
			self.assertTrue(notify.is_bulk())
		finally:
			frappe.local.job, frappe.local.form_dict = job, form

	def test_a_held_owner_notice_is_not_sent_after_the_switch_goes_on(self):  # NS-09, row 11
		frappe.db.set_value("Customer", self.customer.name, "estate_status_override", "Force Suspended")
		with patch.object(frappe.db, "commit"):
			self.capture(escalation.notify_owners_of_suspensions)
			self.assertEqual(str(frappe.db.get_value("Unit", self.unit.name, "suspension_notified_on")), today())
			set_estate_setting(self, self.company, notifications_enabled=1)
			sent, mail = self.capture(escalation.notify_owners_of_suspensions)
		self.assertFalse([c for c in mail if self.unit.name in c.kwargs.get("message", "")])

	def test_automated_staff_mail_is_held_and_an_alert_is_sent(self):
		for alert, expected in ((False, 0), (True, 1)):
			with patch.object(frappe, "sendmail") as mail:
				notify.send_staff_email("k", self.company, ["office@kingsbay.example"], "s", "b", alert=alert)
			self.assertEqual(mail.call_count, expected)


class TestDataImport(MessagingBase):
	def setUp(self):
		super().setUp()
		set_estate_setting(self, self.company, notifications_enabled=1)

	def importing(self):
		frappe.flags.in_import = True
		self.addCleanup(frappe.flags.pop, "in_import", None)

	def test_an_import_sends_and_queues_nothing(self):  # NS-11
		self.importing()
		with patch.object(frappe, "sendmail") as mail, patch(TMPL) as tmpl, patch.object(frappe, "enqueue", wraps=ENQUEUE) as queued:
			invoice = _make_invoice(self.company, self.customer.name)
			direct = notify.send("issue_update", self.company, self.rita.name, ["I", "Closed"], subject="s", email_body="b", auto=False)
			notify.send_staff_email("k", self.company, ["office@kingsbay.example"], "s", "b", alert=True)
		self.assertEqual(direct["whatsapp"], "suppressed")
		self.assertFalse([c for c in queued.call_args_list if "estate_ops.whatsapp.notify" in str(c.args[:1])])
		mail.assert_not_called()
		tmpl.assert_not_called()
		self.assertTrue(invoice.name)

	def test_an_import_cannot_appoint_a_deputy(self):  # NS-12
		self.importing()
		unit = frappe.get_doc("Unit", self.unit.name)
		row = next(r for r in unit.occupants if r.contact == self.ada.name)
		row.role = "Deputy"
		self.assertRaisesRegex(frappe.ValidationError, "Data Import cannot set the Deputy", unit.save, ignore_permissions=True)
		unit = frappe.get_doc("Unit", self.unit.name)
		newcomer = make_contact("Newdep")
		unit.append("occupants", {"contact": newcomer.name, "customer": self.customer.name, "role": "Deputy", "active_from": add_days(today(), -1)})
		self.assertRaisesRegex(frappe.ValidationError, "Data Import cannot set the Deputy", unit.save, ignore_permissions=True)

	def test_an_import_cannot_promote_an_occupant(self):  # NS-12
		self.importing()
		unit = frappe.get_doc("Unit", self.unit.name)
		for row in unit.occupants:
			if row.contact == self.rita.name:
				row.active_to = add_days(today(), -1)
			elif row.contact == self.ada.name:
				row.role = "Primary Resident"
		self.assertRaisesRegex(frappe.ValidationError, "Data Import cannot make", unit.save, ignore_permissions=True)
