"""Licence hold, as decided on 19 Dec (spec 9.2, open decision 6 settled as (a)): invoices are raised silently, payments
post at once, the suspension jobs pause, and the payment receipt to the resident is the one notice that still goes out.
A renewal restores the paused jobs with no manual step.

Queued notices are run the way a worker runs them on hold: enforce.before_job() first (which mutes e-mail), then the task."""

from unittest.mock import patch

import frappe

from estate_ops.licensing import api, enforce, scheduler
from estate_ops.licensing.test_licensing import st
from estate_ops.access.test_occupancy_model import _make_invoice
from estate_ops.whatsapp import notify
from estate_ops.whatsapp.test_notification_rules import TMPL, RulesBase, _payment_for

SUSPENSION_JOBS = (
	"estate_ops.billing.suspension.run_monthly_check",
	"estate_ops.billing.presuspension.run_daily",
	"estate_ops.portal.escalation.notify_owners_of_suspensions",
)


class HoldBase(RulesBase):
	def setUp(self):
		super().setUp()
		self.licence = st("hold")
		p = patch.object(api, "state", side_effect=lambda *a, **k: self.licence)
		p.start()
		self.addCleanup(p.stop)
		self.queued = []
		q = patch.object(notify, "_enqueue", side_effect=lambda method, **kw: self.queued.append((method, kw)))
		q.start()
		self.addCleanup(q.stop)
		self.addCleanup(setattr, frappe.flags, "mute_emails", False)

	def run_queue_as_worker(self):
		"""What the worker does with each queued notice: the hold's job hook, then the task."""
		jobs, self.queued = self.queued, []
		for method, kw in jobs:
			enforce.before_job()
			notify.run_queued(method, False, kw)
		return [m for m, _ in jobs]

	def logged(self, key, status=None):
		filters = {"template_key": key, "creation": [">=", self.started]}
		if status:
			filters["status"] = status
		return frappe.get_all("Estate Notification Log", filters=filters, fields=["status", "channel", "detail", "reference_name"])


class TestPaymentsAndReceiptsOnHold(HoldBase):
	def setUp(self):
		super().setUp()
		self.started = frappe.utils.now_datetime()

	def test_a_payment_during_hold_posts_exactly_once_and_only_its_receipt_goes_out(self):
		with patch.object(frappe, "sendmail") as mail, patch(TMPL) as tmpl, \
				patch("estate_ops.portal.documents.receipt_pdf_bytes", return_value=b"%PDF"), \
				patch("estate_ops.portal.documents.invoice_pdf_bytes", return_value=b"%PDF"):
			invoice = _make_invoice(self.company, self.customer.name)  # raised during hold
			ran = self.run_queue_as_worker()  # its notice job runs before anyone pays
			payment = _payment_for(invoice)  # recorded during hold (as the Master records cash and transfers)
			ran += self.run_queue_as_worker()
			from estate_ops.payments import jobs

			jobs.retry_unposted()  # the payment job that runs on hold posts nothing twice

		self.assertEqual(sorted(ran), ["send_invoice_issued", "send_payment_receipt"])
		# posted at once, exactly once
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoice.name, "outstanding_amount"), 0)
		self.assertEqual(frappe.db.count("Payment Entry Reference", {"reference_name": invoice.name, "docstatus": 1}), 1)
		self.assertEqual(frappe.db.get_value("Payment Entry", payment.name, "docstatus"), 1)
		# the receipt is sent, at once (the queue's flush job is muted on hold)
		self.assertEqual(mail.call_count, 1, mail.call_args_list)
		self.assertTrue(mail.call_args.kwargs["subject"].startswith("Payment received"))
		self.assertIs(mail.call_args.kwargs.get("now"), True)
		self.assertEqual(sorted(r.channel for r in self.logged("payment_receipt", "Sent")), ["Email", "WhatsApp"] if tmpl.called else ["Email"])
		# no other notice: the invoice was raised silently
		self.assertFalse([c for c in tmpl.call_args_list if c.args[1] == "inv"])
		self.assertEqual([r.detail for r in self.logged("invoice_issued")], [enforce.NOTICES_STOPPED_REASON])

	def test_the_exception_covers_the_receipt_only_and_ends_with_it(self):
		self.assertTrue(enforce.notices_stopped())
		with enforce.receipt_on_hold() as held:
			self.assertTrue(held)
			self.assertFalse(enforce.notices_stopped())
			self.assertFalse(frappe.are_emails_muted() and not frappe.conf.get("mute_emails"))
			row = frappe._dict(status="Not Sent")
			enforce.email_queue_before_insert(row)
			self.assertEqual(row.status, "Not Sent")  # the receipt's e-mail is not marked unsent
		self.assertTrue(enforce.notices_stopped())  # everything else stays blocked afterwards
		other = frappe._dict(status="Not Sent")
		enforce.email_queue_before_insert(other)
		self.assertEqual(other.status, "Error")
		from estate_ops.whatsapp import client

		with self.assertRaises(enforce.ServiceOnHold):
			client._guard("2348000000000", reply=True)

	def test_every_other_notice_is_still_suppressed(self):
		with patch.object(frappe, "sendmail") as mail, patch(TMPL) as tmpl:
			out = notify.send("invoice_issued", self.company, self.rita.name, ["X"], dual=True, subject="s", email_body="b", auto=False)
		self.assertEqual(out, {"whatsapp": "suppressed", "email": "suppressed"})
		mail.assert_not_called()
		tmpl.assert_not_called()

	def test_not_on_hold_the_receipt_is_an_ordinary_notice(self):
		self.licence = st("active")
		with enforce.receipt_on_hold() as held:
			self.assertFalse(held)
			self.assertFalse(frappe.flags.estavo_hold_receipt)
		with patch.object(frappe, "sendmail") as mail, patch(TMPL), patch("estate_ops.portal.documents.receipt_pdf_bytes", return_value=b"%PDF"):
			notify.send_payment_receipt(_payment_for(_make_invoice(self.company, self.customer.name)).name)
		self.assertNotIn("now", mail.call_args.kwargs)  # queued as usual


class TestJobsOnHold(HoldBase):
	def test_suspension_jobs_pause_and_a_renewal_restores_them_with_no_manual_step(self):
		for method in SUSPENSION_JOBS:
			with self.subTest(method=method):
				self.licence = st("hold")
				job = frappe.get_doc({"doctype": "Scheduled Job Type", "method": method, "frequency": "Daily"})
				with patch("frappe.get_attr") as get_attr, patch.object(job, "db_set"), patch.object(frappe.db, "commit"):
					job.execute()
				get_attr.assert_not_called()  # paused
				self.licence = st("active")  # a new licence: nothing else is done
				with patch("frappe.get_attr") as get_attr, patch.object(job, "db_set"), patch.object(frappe.db, "commit"), \
						patch.object(frappe.db, "rollback"), patch.object(job, "log_status"):
					job.execute()
				get_attr.assert_called_once_with(method)  # runs again

	def test_billing_and_payment_jobs_keep_running_on_hold(self):
		self.licence = st("hold")
		for method in ("estate_ops.billing.monthly.run_for_enabled_estates", "estate_ops.payments.jobs.retry_unposted", "estate_ops.payments.jobs.scheduled_reconcile"):
			self.assertFalse(scheduler.skipped_on_hold(method), method)
		for method in SUSPENSION_JOBS:
			self.assertTrue(scheduler.skipped_on_hold(method), method)
