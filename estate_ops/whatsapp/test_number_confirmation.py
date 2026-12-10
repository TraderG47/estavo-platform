"""The number-confirmation prompt: free-form interactive buttons inside the 24-hour window, the
approved template kingsbay_number_confirmation outside it. Meta reclassified the old
kingsbay_verification_prompt as MARKETING, so it is retired. No test calls Meta or WhatsApp."""

from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.utils.address import unit_address
from estate_ops.utils.estate_test_fixtures import add_occupant, make_company, make_contact, make_customer, make_unit, set_estate_setting, unique_phone
from estate_ops.whatsapp import client, commands, notify, prompts, template_api, verification, webhook

SPEC_BODY = (
	"Account update from Kingsbay Estate: this WhatsApp number has been added to the resident record of {{1}}, {{2}}. "
	"Reply YES to confirm it is your number, or NO if it is not. "
	"This number will not receive estate notices or access codes until it is confirmed."
)
COMPANY = "Number Confirmation Test Co"


class TestTemplateDefinition(IntegrationTestCase):
	def definition(self):
		return template_api.BY_KEY["verification_prompt"]

	def test_it_is_the_requested_utility_template(self):
		d = self.definition()
		payload = template_api.build_payload(d, d["name"])
		self.assertEqual((payload["name"], payload["category"], payload["language"]), ("kingsbay_number_confirmation", "UTILITY", "en"))
		body, footer, buttons = payload["components"]
		self.assertEqual(body["text"], SPEC_BODY)
		self.assertEqual(body["example"], {"body_text": [["Gabriel Adeyemo", "House 17, Unit 2"]]})
		self.assertEqual(footer, {"type": "FOOTER", "text": "Kingsbay Estate Office"})
		self.assertEqual(buttons["buttons"], [{"type": "QUICK_REPLY", "text": "YES"}, {"type": "QUICK_REPLY", "text": "NO"}])

	def test_the_free_form_wording_is_the_template_wording(self):
		self.assertEqual(prompts.NUMBER_CONFIRMATION_BODY, SPEC_BODY)
		self.assertEqual(prompts.render("Gabriel Adeyemo", "House 17, Unit 2"), SPEC_BODY.replace("{{1}}", "Gabriel Adeyemo").replace("{{2}}", "House 17, Unit 2"))

	def test_the_old_marketing_template_is_no_longer_defined_or_used(self):
		self.assertNotIn("kingsbay_verification_prompt", [t["name"] for t in template_api.TEMPLATES])
		self.assertEqual([t["name"] for t in template_api.TEMPLATES].count("kingsbay_number_confirmation"), 1)

	def test_retiring_the_old_template_drops_its_local_row_and_setting(self):
		from estate_ops.patches import retire_verification_prompt_template as patch_mod

		make_company(COMPANY)
		frappe.get_doc({"doctype": "WhatsApp Template Status", "template_key": "verification_prompt", "template_name": "kingsbay_verification_prompt", "version": 1,
			"status": "APPROVED", "category": "MARKETING", "language": "en", "estate_settings_field": "wa_template_verification_prompt"}).insert(ignore_permissions=True)
		set_estate_setting(self, COMPANY, wa_template_verification_prompt="kingsbay_verification_prompt")
		patch_mod.execute()
		self.assertFalse(frappe.db.exists("WhatsApp Template Status", "kingsbay_verification_prompt"))
		self.assertFalse(frappe.db.get_value("Estate Settings", COMPANY, "wa_template_verification_prompt"))

	def test_delete_remote_calls_meta_with_the_name(self):
		with patch.object(template_api, "_config", return_value=("tok", "WABA1")), patch("estate_ops.whatsapp.template_api.requests.delete") as delete:
			delete.return_value = MagicMock(ok=True, json=lambda: {"success": True})
			self.assertEqual(template_api.delete_remote("kingsbay_verification_prompt"), {"success": True})
		self.assertEqual(delete.call_args.kwargs["params"], {"name": "kingsbay_verification_prompt"})
		self.assertTrue(delete.call_args.args[0].endswith("/WABA1/message_templates"))


class TestSending(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY)
		frappe.db.commit()

	def setUp(self):
		self.phone = unique_phone()
		self.contact = make_contact("Gabriel", self.phone)
		self.contact.reload()
		self.contact.last_name = "Adeyemo"
		self.contact.save(ignore_permissions=True)  # full_name is computed on save
		self.customer = make_customer(f"Conf {frappe.generate_hash(length=5)}")
		self.unit = make_unit(COMPANY, unit_type="Standalone", building_type="Standalone")
		add_occupant(self.unit, self.contact, self.customer, role="Household", whatsapp_verified=0)
		self.row = frappe.db.sql("select name, parent as unit, contact, customer from `tabUnit Occupant` where contact = %s", self.contact.name, as_dict=True)[0]
		set_estate_setting(self, COMPANY, notifications_enabled=1, wa_template_verification_prompt="kingsbay_number_confirmation")
		patcher = patch.object(frappe.db, "commit")
		patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.db.rollback()

	def in_window(self):
		frappe.get_doc({"doctype": "WhatsApp Message Log", "message_id": f"wamid.{frappe.generate_hash(length=12)}", "phone_number": "234" + self.phone[1:], "contact": self.contact.name, "message_body": "hi"}).insert(ignore_permissions=True)

	def text(self):
		return prompts.render(frappe.db.get_value("Contact", self.contact.name, "full_name"), unit_address(self.unit.name))

	def test_inside_the_window_it_goes_as_a_free_form_interactive_message(self):
		self.in_window()
		with patch.object(client, "send_interactive_buttons") as interactive, patch.object(client, "send_template_message") as template:
			result = notify.send_verification_prompt(self.row)
		self.assertEqual(result["whatsapp"], "sent")
		template.assert_not_called()
		args = interactive.call_args
		self.assertEqual((args.args[1], args.args[2], args.kwargs["footer"]), (self.text(), ["YES", "NO"], "Kingsbay Estate Office"))
		self.assertIn("resident record of Gabriel Adeyemo", args.args[1])
		self.assertIn(unit_address(self.unit.name), args.args[1])

	def test_outside_the_window_the_template_is_used_with_yes_no_buttons(self):
		with patch.object(client, "send_interactive_buttons") as interactive, patch.object(client, "send_template_message") as template:
			result = notify.send_verification_prompt(self.row, auto=False)
		self.assertEqual(result["whatsapp"], "sent")
		interactive.assert_not_called()
		self.assertEqual(template.call_args.args[1], "kingsbay_number_confirmation")
		self.assertEqual(template.call_args.args[2], ["Gabriel Adeyemo", unit_address(self.unit.name)])
		self.assertEqual(template.call_args.kwargs["quick_replies"], ["YES", "NO"])

	def test_an_interactive_failure_falls_back_to_the_template(self):
		self.in_window()
		with patch.object(client, "send_interactive_buttons", side_effect=RuntimeError("window closed")), patch.object(client, "send_template_message") as template:
			self.assertEqual(notify.send_verification_prompt(self.row)["whatsapp"], "sent")
		template.assert_called_once()

	def test_the_master_switch_never_holds_the_prompt(self):
		"""User, 10 Dec 2026: the number-confirmation prompt is exempt from the notifications master switch."""
		self.in_window()
		set_estate_setting(self, COMPANY, notifications_enabled=0)
		with patch.object(client, "send_interactive_buttons") as interactive:
			self.assertEqual(notify.send_verification_prompt(self.row, auto=True)["whatsapp"], "sent")
			self.assertEqual(notify.send_verification_prompt(self.row, auto=False)["whatsapp"], "sent")
		self.assertEqual(interactive.call_count, 2)
		self.assertEqual(frappe.db.get_value("Estate Settings", COMPANY, "notifications_enabled"), 0)  # the switch itself is untouched

	def test_the_prompt_is_not_repeated_within_a_day(self):
		self.in_window()
		with patch.object(client, "send_interactive_buttons") as interactive:
			notify.send_verification_prompt(self.row)
			self.assertEqual(notify.send_verification_prompt(self.row)["whatsapp"], "duplicate")
		interactive.assert_called_once()

	def test_a_resident_who_just_messaged_gets_the_same_wording_as_buttons(self):
		reply = verification.handle_unverified_message(self.row, "hello")[0]
		self.assertIsInstance(reply, prompts.ButtonPrompt)
		self.assertEqual((str(reply), reply.buttons, reply.footer), (self.text(), ("YES", "NO"), "Kingsbay Estate Office"))
		with patch.object(client, "send_interactive_buttons") as interactive, patch.object(client, "send_text_message") as plain:
			commands.send_reply("234800", [reply, "next part"])
		interactive.assert_called_once_with("234800", self.text(), ["YES", "NO"], footer="Kingsbay Estate Office")
		plain.assert_called_once_with("234800", "next part")  # ordinary parts are still plain text

	def test_typed_yes_no_and_both_kinds_of_button_reply_work(self):
		for message, expected in (
			({"type": "text", "text": {"body": "YES"}}, "YES"),
			({"type": "text", "text": {"body": "no"}}, "no"),
			({"type": "interactive", "interactive": {"type": "button_reply", "button_reply": {"id": "YES", "title": "YES"}}}, "YES"),
			({"type": "interactive", "interactive": {"type": "button_reply", "button_reply": {"id": "NO", "title": "NO"}}}, "NO"),
			({"type": "button", "button": {"payload": "YES", "text": "YES"}}, "YES"),
			({"type": "button", "button": {"payload": "NO", "text": "NO"}}, "NO"),
		):
			self.assertEqual(webhook.inbound_text(message), expected, message)
		with patch("estate_ops.whatsapp.verification.frappe.sendmail"):
			verification.handle_unverified_message(self.row, webhook.inbound_text({"type": "interactive", "interactive": {"button_reply": {"id": "YES", "title": "YES"}}}))
		self.assertEqual(frappe.db.get_value("Unit Occupant", self.row.name, "whatsapp_verified"), 1)

	def test_a_no_button_denies_exactly_like_typing_no(self):
		with patch("estate_ops.whatsapp.verification.frappe.sendmail"):
			verification.handle_unverified_message(self.row, webhook.inbound_text({"type": "interactive", "interactive": {"button_reply": {"id": "NO", "title": "NO"}}}))
		self.assertEqual(frappe.db.get_value("Unit Occupant", self.row.name, "whatsapp_verified"), 0)
		self.assertTrue(verification.is_blocked(self.contact.name))

	def test_the_interactive_message_has_the_right_shape(self):
		with patch.object(client, "_config", return_value=("tok", "123")), patch("estate_ops.whatsapp.client.requests.post") as post:
			client.send_interactive_buttons("234800", "Body text", ["YES", "NO"], footer="Kingsbay Estate Office")
		sent = post.call_args.kwargs["json"]
		self.assertEqual((sent["type"], sent["to"]), ("interactive", "234800"))
		self.assertEqual(sent["interactive"]["type"], "button")
		self.assertEqual(sent["interactive"]["body"], {"text": "Body text"})
		self.assertEqual(sent["interactive"]["footer"], {"text": "Kingsbay Estate Office"})
		self.assertEqual([(b["type"], b["reply"]) for b in sent["interactive"]["action"]["buttons"]], [("reply", {"id": "YES", "title": "YES"}), ("reply", {"id": "NO", "title": "NO"})])
