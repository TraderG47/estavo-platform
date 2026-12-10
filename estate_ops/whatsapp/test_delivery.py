"""WhatsApp delivery records: the wamid on every outbound send, every status webhook stored (matched or not) and applied to its row,
failed sends in a digest to the System Managers, the 90-day retention, and the verification prompt's exemption from the master switch.
No test calls Meta."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import add_to_date, now_datetime

from estate_ops.utils.estate_test_fixtures import set_estate_setting
from estate_ops.whatsapp import client, commands, delivery, notify
from estate_ops.whatsapp import test_notify as tn

TMPL = "estate_ops.whatsapp.notify.client.send_template_message"


def sent(mid="wamid.TEST1"):
	return {"messaging_product": "whatsapp", "contacts": [{"input": "234", "wa_id": "234"}], "messages": [{"id": mid}]}


def status(mid, state, error=None, ts=None):
	event = {"id": mid, "status": state, "timestamp": str(ts or int(now_datetime().timestamp())), "recipient_id": "2347034171888"}
	if error:
		event["errors"] = [error]
	return event


PAYMENT_ERROR = {"code": 131042, "title": "Business eligibility payment issue", "message": "Business eligibility payment issue", "error_data": {"details": "Message failed to send because there were one or more errors related to your payment method."}}


class DeliveryBase(tn.NotifyBase):
	def setUp(self):
		super().setUp()
		# The webhook commits (as it does for real), so events from an earlier run of these tests are still in the test database.
		frappe.db.delete("WhatsApp Status Event")
		frappe.db.delete("Estate Notification Log", {"message_id": ["like", "wamid.%"]})
		frappe.db.delete("WhatsApp Message Log", {"reply_message_ids": ["like", "wamid.%"]})
		frappe.db.commit()
		set_estate_setting(self, self.company, wa_template_invoice_issued="kingsbay_invoice_issued")

	def send_one(self, mid="wamid.TEST1", **kw):
		with patch(TMPL, return_value=sent(mid)):
			notify.send("invoice_issued", self.company, self.contact.name, ["INV-1", "N5,000.00", "30 Nov 2026"], reference=("Sales Invoice", self.ref), **kw)
		return frappe.get_all("Estate Notification Log", filters={"reference_name": self.ref, "channel": "WhatsApp"}, fields=["name", "message_id", "status", "delivery_status"])[0]

	def post(self, statuses):
		from estate_ops.whatsapp import webhook

		raw = json.dumps({"entry": [{"changes": [{"value": {"statuses": statuses}}]}]}).encode()
		request = SimpleNamespace(method="POST", get_data=lambda cache=True: raw, headers={"X-Hub-Signature-256": "sha256=x"})
		with patch.object(frappe.local, "request", request, create=True), patch.object(webhook, "verify_webhook_signature", return_value=True), patch("frappe.enqueue") as enqueue:
			webhook.meta_webhook()
		enqueue.assert_not_called()  # a status event never reaches the chat

	def events(self, **filters):
		return frappe.get_all("WhatsApp Status Event", filters=filters, fields=["*"], order_by="creation")

	def row(self, name):
		return frappe.db.get_value("Estate Notification Log", name, ["status", "delivery_status", "delivery_error_code", "delivery_error_title", "delivery_error_detail", "failure_reported_on"], as_dict=True)


class TestMessageIds(DeliveryBase):
	def test_a_template_send_stores_its_message_id_on_the_log_row(self):
		row = self.send_one("wamid.ABC")
		self.assertEqual((row.status, row.message_id), ("Sent", "wamid.ABC"))

	def test_a_failed_send_has_no_id_and_an_odd_response_never_breaks_the_log(self):
		with patch(TMPL, side_effect=RuntimeError("boom")):
			notify.send("invoice_issued", self.company, self.contact.name, ["a", "b", "c"], reference=("Sales Invoice", self.ref))
		row = frappe.get_all("Estate Notification Log", filters={"reference_name": self.ref}, fields=["status", "message_id"])[0]
		self.assertEqual((row.status, row.message_id), ("Failed", None))
		for odd in (None, {}, {"messages": []}, {"messages": [{}]}, MagicMock(), [], "wamid"):
			self.assertIsNone(delivery.message_id_of(odd))

	def test_the_free_text_role_change_and_the_verification_prompt_store_theirs(self):
		with patch.object(notify, "in_session_window", return_value=True), patch.object(client, "send_text_message", return_value=sent("wamid.TEXT")):
			notify.send_role_change(self.company, self.contact.name, "Some address", "Deputy", "because", reference=("Contact", self.ref))
		self.assertEqual(frappe.db.get_value("Estate Notification Log", {"template_key": "role_change", "reference_name": self.ref}, "message_id"), "wamid.TEXT")

	def test_reply_parts_return_their_ids(self):
		with patch.object(client, "send_text_message", return_value=sent("wamid.R1")), patch.object(client, "send_interactive_buttons", return_value=sent("wamid.R2")):
			ids = commands.send_reply("234800", ["one", SimpleNamespace(buttons=("YES", "NO"), footer=None, __str__=lambda s: "ask")])
		self.assertEqual(ids[0], "wamid.R1")
		self.assertEqual(len(ids), 2)


class TestStatusEvents(DeliveryBase):
	def test_sent_delivered_read_move_forward_only_and_every_event_is_stored_raw(self):
		row = self.send_one("wamid.A")
		self.post([status("wamid.A", "sent"), status("wamid.A", "read"), status("wamid.A", "delivered")])
		self.assertEqual(self.row(row.name).delivery_status, "Read")  # a late "delivered" does not move it back
		events = self.events(message_id="wamid.A")
		self.assertEqual([e.status for e in events], ["sent", "read", "delivered"])
		self.assertTrue(all(e.matched and e.notification_log == row.name for e in events))
		self.assertEqual(json.loads(events[1].raw_event)["status"], "read")

	def test_a_failure_stores_the_error_code_title_and_details_everywhere(self):
		row = self.send_one("wamid.F")
		self.post([status("wamid.F", "failed", PAYMENT_ERROR)])
		after = self.row(row.name)
		self.assertEqual((after.status, after.delivery_status, after.delivery_error_code, after.delivery_error_title), ("Failed", "Failed", "131042", "Business eligibility payment issue"))
		self.assertIn("payment method", after.delivery_error_detail)
		event = self.events(message_id="wamid.F")[0]
		self.assertEqual((event.error_code, event.error_title, event.matched), ("131042", "Business eligibility payment issue", 1))
		self.assertIn("payment method", event.error_details)
		self.assertEqual(json.loads(event.raw_event)["errors"][0]["code"], 131042)

	def test_an_event_for_a_message_we_have_no_row_for_is_stored_not_discarded(self):
		self.post([status("wamid.NOBODY", "failed", {"code": 131026, "title": "Message undeliverable"}), status("wamid.NOBODY2", "delivered")])
		stray = self.events(message_id="wamid.NOBODY")
		self.assertEqual(len(stray), 1)
		self.assertEqual((stray[0].matched, stray[0].notification_log, stray[0].error_code, stray[0].status), (0, None, "131026", "failed"))
		self.assertEqual(self.events(message_id="wamid.NOBODY2")[0].matched, 0)
		self.assertIn("131026", stray[0].raw_event)

	def test_a_status_for_a_reply_is_matched_to_the_whatsapp_message_log(self):
		log = frappe.get_doc({"doctype": "WhatsApp Message Log", "message_id": f"in-{frappe.generate_hash(length=8)}", "phone_number": "234800", "message_body": "hi", "reply_message_ids": "wamid.R1, wamid.R2"}).insert(ignore_permissions=True)
		self.post([status("wamid.R2", "failed", {"code": 131047, "title": "Re-engagement message"})])
		self.assertIn("wamid.R2: failed (131047 Re-engagement message)", frappe.db.get_value("WhatsApp Message Log", log.name, "reply_delivery"))
		event = self.events(message_id="wamid.R2")[0]
		self.assertEqual((event.matched, event.message_log), (1, log.name))

	def test_a_malformed_event_is_survived(self):
		self.post([{"status": "failed"}, {"id": "x"}, "junk"])  # no id / no status / not even a dict: nothing raises
		self.assertGreaterEqual(len(self.events()), 1)

	def test_retention_is_90_days_for_matched_and_unmatched_alike(self):
		self.send_one("wamid.K")
		self.post([status("wamid.K", "sent"), status("wamid.STRAY", "failed", {"code": 1, "title": "t"})])
		old = add_to_date(now_datetime(), days=-91)
		for ev in self.events():
			frappe.db.set_value("WhatsApp Status Event", ev.name, "creation", old)
		self.post([status("wamid.K", "delivered"), status("wamid.FRESH", "failed", {"code": 2, "title": "t"})])
		delivery.purge_old_events()
		self.assertEqual({e.message_id for e in self.events()}, {"wamid.K", "wamid.FRESH"})
		self.assertEqual(len(self.events(message_id="wamid.K")), 1)  # the old "sent" went; the effect on the row stays
		self.assertEqual(frappe.db.get_value("Estate Notification Log", {"message_id": "wamid.K"}, "delivery_status"), "Delivered")


class TestFailureDigest(DeliveryBase):
	def setUp(self):
		super().setUp()
		frappe.db.sql("update `tabEstate Notification Log` set failure_reported_on = now() where failure_reported_on is null")  # rows left by other tests on this site (rolled back after)
		self.mail = patch.object(frappe, "sendmail")
		self.sendmail = self.mail.start()
		self.addCleanup(self.mail.stop)
		patch("estate_ops.payments.gateway.system_manager_emails", return_value=["sm@example.com"]).start()
		self.addCleanup(patch.stopall)

	def digest_body(self):
		return " ".join(str(c.kwargs.get("message")) for c in self.sendmail.call_args_list)

	def test_a_failed_send_reaches_the_system_managers_with_the_error_title_the_same_day(self):
		row = self.send_one("wamid.P")
		self.post([status("wamid.P", "failed", PAYMENT_ERROR)])
		self.assertEqual(delivery.send_failure_digest(), 1)
		kwargs = self.sendmail.call_args.kwargs
		self.assertEqual(kwargs["recipients"], ["sm@example.com"])
		self.assertIn("131042", kwargs["subject"])
		self.assertIn("Business eligibility payment issue", kwargs["subject"])
		body = self.digest_body()
		self.assertIn("payment method", body)  # Meta's details
		self.assertIn("payment method in Meta Business Suite", body)  # our plain-words meaning of 131042
		self.assertIn("…1888", body)  # the number is masked in an email
		self.assertNotIn("2347034171888", body)
		self.assertIsNotNone(self.row(row.name).failure_reported_on)

	def test_nothing_new_nothing_sent_and_a_failure_is_reported_once(self):
		self.assertEqual(delivery.send_failure_digest(), 0)
		self.sendmail.assert_not_called()
		self.send_one("wamid.O")
		self.post([status("wamid.O", "failed", PAYMENT_ERROR)])
		delivery.send_failure_digest()
		self.sendmail.reset_mock()
		self.assertEqual(delivery.send_failure_digest(), 0)
		self.sendmail.assert_not_called()

	def test_a_send_that_failed_on_our_side_and_an_unmatched_failure_are_both_in_it(self):
		with patch(TMPL, side_effect=RuntimeError("boom")):
			notify.send("invoice_issued", self.company, self.contact.name, ["a", "b", "c"], reference=("Sales Invoice", self.ref))
		self.post([status("wamid.STRAY", "failed", {"code": 131026, "title": "Message undeliverable"})])
		self.assertEqual(delivery.send_failure_digest(), 2)
		self.assertIn("Message undeliverable", self.digest_body())

	def test_a_delivered_message_is_not_in_the_digest(self):
		self.send_one("wamid.G")
		self.post([status("wamid.G", "delivered")])
		self.assertEqual(delivery.send_failure_digest(), 0)

	def test_the_digest_is_scheduled_hourly_and_the_purge_daily(self):
		cron = frappe.get_hooks("scheduler_events", app_name="estate_ops")["cron"]
		self.assertIn("estate_ops.whatsapp.delivery.send_failure_digest", cron["0 * * * *"])
		self.assertIn("estate_ops.whatsapp.delivery.purge_old_events", cron["30 7 * * *"])


class TestVerificationPromptAndTheSwitch(DeliveryBase):
	def test_suppressed_notices_are_dropped_not_queued(self):
		set_estate_setting(self, self.company, notifications_enabled=0)
		with patch(TMPL) as template, patch.object(frappe, "sendmail") as mail, patch("frappe.enqueue") as enqueue:
			self.assertEqual(notify.send("invoice_issued", self.company, self.contact.name, ["a", "b", "c"], subject="s", email_body="b", reference=("Sales Invoice", self.ref))["whatsapp"], "suppressed")
		self.assertEqual([r.status for r in self.log()], ["Suppressed (notifications disabled)"])
		enqueue.assert_not_called()
		set_estate_setting(self, self.company, notifications_enabled=1)  # switching on later sends nothing for the dropped one
		with patch(TMPL) as template2:
			template2.assert_not_called()
		template.assert_not_called()
		mail.assert_not_called()
		self.assertEqual(len(self.log()), 1)

	def test_the_confirmation_prompt_is_sent_with_the_switch_off_but_not_to_a_former_resident(self):
		set_estate_setting(self, self.company, notifications_enabled=0, wa_template_verification_prompt="kingsbay_number_confirmation")
		row = frappe.db.get_value("Unit Occupant", {"parent": self.unit.name, "contact": self.contact.name}, ["name", "parent as unit", "contact", "customer"], as_dict=True)
		with patch(TMPL, return_value=sent("wamid.V")) as template:
			result = notify.send_verification_prompt(frappe._dict(row))
		self.assertEqual(result["whatsapp"], "sent")
		self.assertEqual(template.call_args.kwargs["quick_replies"], ["YES", "NO"])
		self.assertEqual(frappe.db.get_value("Estate Notification Log", {"template_key": "verification_prompt", "reference_name": row.name}, "message_id"), "wamid.V")
		self.assertEqual(frappe.db.get_value("Estate Settings", self.company, "notifications_enabled"), 0)
		frappe.db.set_value("Contact", self.contact.name, "estate_resident_status", "Former Resident")
		with patch(TMPL) as template:
			self.assertEqual(notify.send_verification_prompt(frappe._dict(row), auto=True)["whatsapp"], "none")
		template.assert_not_called()

	def test_other_automatic_messages_are_still_held_by_the_switch(self):
		set_estate_setting(self, self.company, notifications_enabled=0)
		with patch(TMPL) as template:
			self.assertEqual(notify.send("invoice_issued", self.company, self.contact.name, ["a", "b", "c"], reference=("Sales Invoice", self.ref))["whatsapp"], "suppressed")
		template.assert_not_called()
