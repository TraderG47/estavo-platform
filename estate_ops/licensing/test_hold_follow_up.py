"""A licence hold and an empty credit are one pause (Gabriel, 26 Dec, replacing the 19 Dec rule): the staff tools pause and nothing else. The
residents' notices (invoices, receipts, reminders), the payments, the scheduled jobs and the new visitor codes all carry on."""

from unittest.mock import patch

import frappe

from estate_ops.licensing import api
from estate_ops.licensing.test_licensing import st
from estate_ops.access.test_occupancy_model import _make_invoice
from estate_ops.whatsapp import notify
from estate_ops.whatsapp.test_notification_rules import TMPL, RulesBase, _payment_for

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

	def run_queue_as_worker(self):
		"""What the worker does with each queued notice."""
		jobs, self.queued = self.queued, []
		for method, kw in jobs:
			notify.run_queued(method, False, kw)
		return [m for m, _ in jobs]

	def logged(self, key, status=None):
		filters = {"template_key": key, "creation": [">=", self.started]}
		if status:
			filters["status"] = status
		return frappe.get_all("Estate Notification Log", filters=filters, fields=["status", "channel", "detail", "reference_name"])


class TestResidentNoticesOnAHold(HoldBase):
	def setUp(self):
		super().setUp()
		self.started = frappe.utils.now_datetime()

	def test_a_payment_during_a_hold_posts_once_and_the_invoice_notice_and_receipt_both_go_out(self):
		with patch.object(frappe, "sendmail") as mail, patch(TMPL) as tmpl, \
				patch("estate_ops.portal.documents.receipt_pdf_bytes", return_value=b"%PDF"), \
				patch("estate_ops.portal.documents.invoice_pdf_bytes", return_value=b"%PDF"):
			invoice = _make_invoice(self.company, self.customer.name)
			ran = self.run_queue_as_worker()
			payment = _payment_for(invoice)
			ran += self.run_queue_as_worker()
			from estate_ops.payments import jobs

			jobs.retry_unposted()
		self.assertEqual(sorted(ran), ["send_invoice_issued", "send_payment_receipt"])
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoice.name, "outstanding_amount"), 0)
		self.assertEqual(frappe.db.count("Payment Entry Reference", {"reference_name": invoice.name, "docstatus": 1}), 1)
		self.assertEqual(frappe.db.get_value("Payment Entry", payment.name, "docstatus"), 1)
		subjects = [c.kwargs["subject"] for c in mail.call_args_list]
		self.assertTrue(any(x.startswith("Payment received") for x in subjects), subjects)
		self.assertGreaterEqual(len(subjects), 2, subjects)  # the invoice notice is sent too
		self.assertTrue(self.logged("invoice_issued", "Sent"))
		self.assertFalse(frappe.flags.mute_emails)

	def test_no_notice_is_suppressed_by_a_hold(self):
		with patch.object(frappe, "sendmail") as mail, patch(TMPL):
			out = notify.send("invoice_issued", self.company, self.rita.name, ["X"], dual=True, subject="s", email_body="b", auto=False)
		self.assertNotEqual(out, {"whatsapp": "suppressed", "email": "suppressed"})
		mail.assert_called()

	def test_whatsapp_is_not_refused_by_a_hold(self):
		from estate_ops.whatsapp import client

		with patch("estate_ops.whatsapp.channel.require"):
			client._guard("2348000000000", reply=True)  # no exception
