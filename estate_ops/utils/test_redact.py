"""Secrets are redacted in every log (browser addendum §6; R-01 to R-04, R-06, R-07)."""

from email import message_from_string
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.utils import redact as mod

SITE = "https://portal.example.test"
PAY = f"{SITE}/p/eyJjIjoiQWRhIn0.abcdefa9f3"
ISSUE = f"{SITE}/i/SVNTLTAwMXwxNzAw.0123456789b7c1"
LOGIN = f"{SITE}/api/method/frappe.www.login.login_via_key?key=0f1e2d3c4b5a69788796a5b4c3d2e1f0"
RESET = f"{SITE}/update-password?key=AbC123xyz987LMN456opq"
GATE = "ab" * 30 + "cd12"
SECRETS = ("eyJjIjoiQWRhIn0.abcdefa9f3", "SVNTLTAwMXwxNzAw.0123456789b7c1", "0f1e2d3c4b5a69788796a5b4c3d2e1f0", "AbC123xyz987LMN456opq", GATE)


class TestRedact(IntegrationTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def assertClean(self, text):
		for secret in SECRETS:
			self.assertNotIn(secret, text or "")

	def test_each_kind_keeps_only_the_last_four_characters(self):
		for before, after in (
			(f"Pay now: {PAY}.", f"Pay now: {SITE}/p/…a9f3."),
			(ISSUE, f"{SITE}/i/…b7c1"),
			(f"{SITE}/n/abcdefghij1234", f"{SITE}/n/…1234"),
			(LOGIN, f"{SITE}/api/method/frappe.www.login.login_via_key?key=…e1f0"),
			(RESET, f"{SITE}/update-password?key=…6opq"),
			(f"<a href='{RESET}&amp;x=1'>", f"<a href='{SITE}/update-password?key=…6opq&amp;x=1'>"),
			(f"ESTAVO-GATEKEY:{GATE}", "ESTAVO-GATEKEY:…cd12"),
			(GATE, "…cd12"),
		):
			self.assertEqual(mod.redact(before), after)
			self.assertEqual(mod.redact(after), after)

	def test_exit_references_and_ordinary_text_are_unchanged(self):
		for text in ("ESTAVO-EXIT:EXIT-2026-00001", "See /gate?exit=EXIT-2026-00001", "Visit /my-estate/pay and /p/faq", "monkey=banana", ""):
			self.assertEqual(mod.redact(text), text)

	def message_log(self, body, reply=None):
		return frappe.get_doc({"doctype": "WhatsApp Message Log", "message_id": f"wamid.{frappe.generate_hash(length=12)}", "phone_number": "2348000000000", "message_body": body, "reply_body": reply}).insert(ignore_permissions=True)

	def test_the_message_log_in_both_directions(self):
		log = self.message_log(f"is this right {PAY} and {GATE}", f"Tap to log in:\n{LOGIN}")
		stored = frappe.db.get_value("WhatsApp Message Log", log.name, ["message_body", "reply_body"])
		self.assertClean(" ".join(stored))
		self.assertIn("…a9f3", stored[0])
		log.reply_body = RESET
		log.save(ignore_permissions=True)
		self.assertClean(frappe.db.get_value("WhatsApp Message Log", log.name, "reply_body"))

	def test_error_log_and_notification_log(self):
		error = frappe.log_error(title=f"send failed {PAY}", message=f"Traceback:\nlink = '{ISSUE}'\nurl = '{LOGIN}'")
		row = frappe.db.get_value("Error Log", error.name, ["method", "error"])
		self.assertClean(" ".join(row))
		note = frappe.get_doc({"doctype": "Estate Notification Log", "template_key": "pay", "status": "Failed", "detail": f"rejected: {PAY}"}).insert(ignore_permissions=True)
		self.assertClean(note.detail)

	def test_an_email_carrying_a_link_is_cleared_after_sending_and_others_are_not(self):
		with patch("frappe.utils.verify_request", create=True):
			frappe.sendmail(recipients=["someone@example.com"], subject="s", message=f"<p>Pay: <a href='{PAY}'>pay</a></p>")
			frappe.sendmail(recipients=["someone@example.com"], subject="s", message="<p>No link here</p>")
		rows = frappe.get_all("Email Queue", fields=["message", "redact_message_after_send"], order_by="creation desc", limit=2)
		plain, linked = rows
		self.assertEqual((linked.redact_message_after_send, plain.redact_message_after_send), (1, 0))
		delivered = "".join(p.get_payload(decode=True).decode() for p in message_from_string(linked.message).walk() if p.get_content_maintype() == "text")
		self.assertIn("abcdefa9f3", delivered)  # the queued copy still has the working link

	def test_old_entries_are_left_alone(self):
		frappe.db.set_default("estate_redaction_since", "2999-01-01 00:00:00")
		doc = frappe.get_doc({"doctype": "Communication", "subject": "s", "content": PAY, "communication_type": "Communication", "communication_medium": "Email"}).insert(ignore_permissions=True)
		mod.scrub_sent_email()
		self.assertIn("abcdefa9f3", frappe.db.get_value("Communication", doc.name, "content"))
		frappe.db.set_default("estate_redaction_since", "2000-01-01 00:00:00")
		frappe.db.set_value("Communication", doc.name, "creation", frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-1), update_modified=False)
		mod.scrub_sent_email()
		self.assertClean(frappe.db.get_value("Communication", doc.name, "content"))
