"""notify.send(): master switch, channels, per-channel logging and de-duplication."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.utils.estate_test_fixtures import add_occupant, make_company, make_contact, make_customer, make_unit, set_estate_setting, unique_phone
from estate_ops.whatsapp import notify, optin

TMPL = "estate_ops.whatsapp.notify.client.send_template_message"


class NotifyBase(IntegrationTestCase):
	def setUp(self):
		self.company = make_company()
		self.unit = make_unit(self.company)
		self.customer = make_customer("Notify Household")
		self.contact = make_contact("Ada", unique_phone())
		self.set_email(f"ada.{frappe.generate_hash(length=5)}@example.com")
		add_occupant(self.unit, self.contact, self.customer, role="Primary Resident", is_primary=1)
		self.ref = f"INV-{frappe.generate_hash(length=8)}"
		set_estate_setting(self, self.company, notifications_enabled=1)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def set_email(self, email, contact=None):
		doc = frappe.get_doc("Contact", (contact or self.contact).name)
		doc.email_ids = []
		doc.append("email_ids", {"email_id": email, "is_primary": 1})
		doc.save(ignore_permissions=True)

	def log(self, **filters):
		return frappe.get_all("Estate Notification Log", filters={"reference_name": self.ref, **filters}, fields=["channel", "status"])


class TestNotify(NotifyBase):
	def _send(self, key="invoice_issued", **kw):
		return notify.send(key, self.company, self.contact.name, ["INV-1", "N5,000.00", "30 Nov 2026"], subject="s", email_body="<p>b</p>", reference=("Sales Invoice", self.ref), **kw)

	# -- master switch
	def test_switch_defaults_off_and_suppresses_everything_with_a_log_row(self):
		from estate_ops.estate_ops.doctype.estate_settings.estate_settings import DEFAULTS

		self.assertEqual(DEFAULTS["notifications_enabled"], 0)
		set_estate_setting(self, self.company, notifications_enabled=0, wa_template_invoice_issued="kingsbay_invoice_issued")
		for dual in (True, False):
			with patch.object(frappe, "sendmail") as mail, patch(TMPL) as tmpl:
				self.assertEqual(self._send(dual=dual), {"whatsapp": "suppressed", "email": "suppressed"})
			mail.assert_not_called()
			tmpl.assert_not_called()
		self.assertEqual({r.status for r in self.log()}, {"Suppressed (notifications disabled)"})

	def test_switch_covers_every_automatic_message_type(self):
		set_estate_setting(self, self.company, notifications_enabled=0)
		for key in notify.SETTING_FIELDS:
			if key in ("household_invite", "verification_prompt"):
				continue  # neither is sent any more: the number owner messages first
			with patch.object(frappe, "sendmail") as mail, patch(TMPL) as tmpl:
				result = notify.send(key, self.company, self.contact.name, ["a", "b", "c"], subject="s", email_body="b", reference=("Contact", self.ref))
			self.assertEqual(result["whatsapp"], "suppressed", key)
			mail.assert_not_called()
			tmpl.assert_not_called()

	def test_command_replies_ignore_the_switch_and_add_invites_nobody(self):
		from estate_ops.access import household
		from estate_ops.whatsapp import commands

		set_estate_setting(self, self.company, notifications_enabled=0, wa_template_household_invite="kingsbay_household_invite")
		label, parts = commands.dispatch(self.contact.name, self.customer.name, "HELP")
		self.assertTrue(parts)
		with patch(TMPL) as tmpl, patch("estate_ops.whatsapp.client.requests.post") as post:
			reply = household.add_requester(self.contact.name, self.customer.name, f"{unique_phone()} Bola Test")
		self.assertEqual(reply, "Done. Ask Bola Test to send HELP to this number to activate their access.")
		tmpl.assert_not_called()
		post.assert_not_called()

	def test_enabled_sends_again(self):
		with patch.object(frappe, "sendmail"):
			self.assertEqual(self._send(dual=True)["email"], "sent")

	# -- dual channel
	def test_dual_sends_whatsapp_and_an_email_copy_with_attachment(self):
		set_estate_setting(self, self.company, wa_template_invoice_issued="kingsbay_invoice_issued")
		with patch.object(frappe, "sendmail") as mail, patch(TMPL) as tmpl:
			result = self._send(dual=True, attachments=lambda: [{"fname": "a.pdf", "fcontent": b"%PDF"}])
		self.assertEqual(result, {"whatsapp": "sent", "email": "sent"})
		self.assertEqual(tmpl.call_args.args[1:], ("kingsbay_invoice_issued", ["INV-1", "N5,000.00", "30 Nov 2026"]))
		self.assertEqual(mail.call_args.kwargs["attachments"], [{"fname": "a.pdf", "fcontent": b"%PDF"}])
		self.assertEqual(sorted((r.channel, r.status) for r in self.log()), [("Email", "Sent"), ("WhatsApp", "Sent")])

	def test_dual_without_template_is_email_only(self):
		with patch.object(frappe, "sendmail") as mail, patch(TMPL) as tmpl:
			self.assertEqual(self._send(dual=True), {"whatsapp": "none", "email": "sent"})
		mail.assert_called_once()
		tmpl.assert_not_called()

	def test_placeholder_email_is_skipped_but_whatsapp_still_goes(self):
		set_estate_setting(self, self.company, wa_template_invoice_issued="t")
		self.set_email("x@residents.invalid")
		with patch.object(frappe, "sendmail") as mail, patch(TMPL):
			self.assertEqual(self._send(dual=True), {"whatsapp": "sent", "email": "none"})
		mail.assert_not_called()

	def test_a_failing_channel_does_not_block_the_other_and_is_logged_separately(self):
		set_estate_setting(self, self.company, wa_template_invoice_issued="t")
		with patch.object(frappe, "sendmail") as mail, patch(TMPL, side_effect=RuntimeError("boom")):
			self.assertEqual(self._send(dual=True), {"whatsapp": "failed", "email": "sent"})
		mail.assert_called_once()
		with patch.object(frappe, "sendmail", side_effect=RuntimeError("smtp")), patch(TMPL) as tmpl:
			self.assertEqual(self._send(dual=True), {"whatsapp": "sent", "email": "failed"})
		tmpl.assert_called_once()
		self.assertEqual(sorted((r.channel, r.status) for r in self.log()), [("Email", "Failed"), ("Email", "Sent"), ("WhatsApp", "Failed"), ("WhatsApp", "Sent")])

	def test_duplicate_protection_is_per_channel(self):
		set_estate_setting(self, self.company, wa_template_invoice_issued="t")
		with patch.object(frappe, "sendmail") as mail, patch(TMPL, side_effect=RuntimeError("boom")):
			self.assertEqual(self._send(dual=True, dedupe_days=7), {"whatsapp": "failed", "email": "sent"})
		# retry: the failed WhatsApp goes now, the email already sent is NOT repeated
		with patch.object(frappe, "sendmail") as mail2, patch(TMPL) as tmpl:
			self.assertEqual(self._send(dual=True, dedupe_days=7), {"whatsapp": "sent", "email": "duplicate"})
		mail2.assert_not_called()
		tmpl.assert_called_once()
		with patch.object(frappe, "sendmail"), patch(TMPL):
			self.assertEqual(self._send(dual=True, dedupe_days=7), {"whatsapp": "duplicate", "email": "duplicate"})

	# -- WhatsApp first
	def test_whatsapp_first_skips_email_when_whatsapp_works(self):
		set_estate_setting(self, self.company, wa_template_issue_update="t")
		with patch.object(frappe, "sendmail") as mail, patch(TMPL):
			self.assertEqual(self._send("issue_update"), {"whatsapp": "sent", "email": "none"})
		mail.assert_not_called()

	def test_whatsapp_first_falls_back_to_email(self):
		with patch.object(frappe, "sendmail") as mail:  # no template name yet
			self.assertEqual(self._send("issue_update"), {"whatsapp": "none", "email": "sent"})
		mail.assert_called_once()
		set_estate_setting(self, self.company, wa_template_issue_update="t")
		with patch.object(frappe, "sendmail") as mail, patch(TMPL, side_effect=RuntimeError("boom")):
			self.assertEqual(self._send("issue_update"), {"whatsapp": "failed", "email": "sent"})

	def test_quick_reply_and_button_params_are_passed(self):
		set_estate_setting(self, self.company, wa_template_payment_receipt="r")
		with patch(TMPL) as tmpl:
			notify.send("payment_receipt", self.company, self.contact.name, ["a"], button_params=["PAY-1"], quick_replies=["YES"])
		self.assertEqual(tmpl.call_args.kwargs, {"button_params": ["PAY-1"], "quick_replies": ["YES"]})

	def test_variables_are_single_line(self):
		self.assertEqual(notify.clean("a\n\n  b\tc"), "a b c")

	def test_nothing_usable_is_logged_as_skipped(self):
		self.set_email("x@residents.invalid")
		self.assertEqual(self._send(), {"whatsapp": "none", "email": "none"})
		self.assertEqual([(r.channel, r.status) for r in self.log()], [("WhatsApp", "Skipped")])  # no template named: on record with that reason
		self.assertEqual(frappe.db.get_value("Estate Notification Log", {"reference_name": self.ref}, "detail"), notify.no_template_reason("invoice_issued"))

	def test_no_mobile_and_no_usable_email_is_logged_as_skipped(self):
		set_estate_setting(self, self.company, wa_template_invoice_issued="kingsbay_invoice_issued")
		self.set_email("x@residents.invalid")
		frappe.db.set_value("Contact", self.contact.name, "mobile_no", None)
		self.assertEqual(self._send(), {"whatsapp": "none", "email": "none"})
		self.assertEqual([(r.channel, r.status) for r in self.log()], [("", "Skipped")])


class TestLevyNotice(NotifyBase):
	def test_levy_notice_goes_to_primary_residents_by_template(self):
		set_estate_setting(self, self.company, wa_template_levy_notice="kingsbay_levy_notice")
		optin.record_opt_in(self.contact.name)
		own = frappe.db.get_value("Contact", self.contact.name, "email_id")
		with patch(TMPL) as tmpl, patch.object(frappe, "sendmail") as mail:
			counts = notify.send_levy_notice(self.company, "New gatehouse construction", "₦15,000", "1 Dec 2026")
		self.assertGreaterEqual(counts["whatsapp"], 1)  # every Primary Resident on this (shared) test site
		self.assertEqual(tmpl.call_args.args[1:], ("kingsbay_levy_notice", ["New gatehouse construction", "₦15,000", "1 Dec 2026"]))
		# an opted-in resident gets no email copy; others on the shared site are emailed, having not opted in
		self.assertNotIn([own], [c.kwargs.get("recipients") for c in mail.call_args_list])

	def test_levy_notice_email_fallback_and_switch(self):
		with patch.object(frappe, "sendmail") as mail:
			counts = notify.send_levy_notice(self.company, "L", "₦1", "1 Dec 2026")
		self.assertGreaterEqual(counts["email"], 1)
		self.assertNotIn("whatsapp", counts)
		self.assertIn("L", mail.call_args.kwargs["subject"])
		set_estate_setting(self, self.company, notifications_enabled=0)
		with patch.object(frappe, "sendmail") as mail:
			self.assertEqual(set(notify.send_levy_notice(self.company, "L", "₦1", "1 Dec 2026")), {"suppressed"})
		mail.assert_not_called()

	def test_levy_notice_is_an_estate_manager_action(self):
		user = f"plain.{frappe.generate_hash(length=6)}@example.com"
		frappe.get_doc({"doctype": "User", "email": user, "first_name": "P", "send_welcome_email": 0, "user_type": "Website User", "roles": [{"role": "Customer"}]}).insert(ignore_permissions=True)
		frappe.set_user(user)
		with self.assertRaises(frappe.PermissionError):
			notify.send_levy_notice(self.company, "L", "₦1", "1 Dec 2026")

	def test_the_old_announcement_method_is_replaced_and_only_published_banners_show(self):
		self.assertFalse(hasattr(notify, "post_announcement"))  # spec addendum: the announcements flow replaces it
		from estate_ops.announcements import service

		banner = frappe.get_doc({"doctype": "Estate Notice", "type": "Banner", "company": self.company, "subject": "Water off Tuesday", "detail": "Maintenance."}).insert(ignore_permissions=True)
		self.assertNotIn(banner.subject, [n.subject for n in notify.recent_notices(self.company)])
		with patch(TMPL) as tmpl, patch.object(frappe, "sendmail") as mail:
			service.publish_banner(banner.name)
		tmpl.assert_not_called()
		mail.assert_not_called()
		self.assertEqual(notify.recent_notices(self.company)[0].subject, "Water off Tuesday")
