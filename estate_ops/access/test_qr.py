"""QR codes on access codes (browser addendum §1; Q-01 to Q-09, Q-17, Q-18)."""

import io
from unittest.mock import MagicMock, patch

import frappe
from PIL import Image

from estate_ops.access import qr, service
from estate_ops.access.test_access_codes import AccessTestBase
from estate_ops.portal.test_resident_pages import PagesBase, page
from estate_ops.utils.estate_test_fixtures import set_estate_setting
from estate_ops.whatsapp import client, commands, webhook


def ok(payload):
	response = MagicMock()
	response.json.return_value = payload
	return response


class QrBase(AccessTestBase):
	def setUp(self):
		super().setUp()
		frappe.conf.whatsapp_access_token, self._token = "test-token", frappe.conf.get("whatsapp_access_token")
		frappe.conf.whatsapp_phone_number_id, self._number = "555", frappe.conf.get("whatsapp_phone_number_id")

	def tearDown(self):
		frappe.conf.whatsapp_access_token, frappe.conf.whatsapp_phone_number_id = self._token, self._number
		super().tearDown()

	def switch(self, on):
		set_estate_setting(self, self.company, send_code_qr_on_whatsapp=1 if on else 0)

	def ask(self, text):
		return commands.dispatch(self.primary.name, self.customer.name, text)[1]

	def deliver(self, parts, upload_fails=False, send_fails=False):
		"""Send the parts through the real client with Meta mocked; returns (calls, sent)."""
		calls, sent = [], []

		def post(url, **kwargs):
			calls.append((url, kwargs))
			if url.endswith("/media"):
				if upload_fails:
					raise ConnectionError("upload failed")
				return ok({"id": "media-1"})
			if send_fails and kwargs["json"]["type"] == "image":
				raise ConnectionError("send failed")
			return ok({"messages": [{"id": f"wamid.{len(calls)}"}]})

		with patch.object(client.requests, "post", side_effect=post):
			commands.send_reply(self.primary_phone, parts, sent)
		return calls, sent


class TestSwitch(QrBase):
	def test_off_is_plain_text_as_before(self):
		self.switch(False)
		[part] = self.ask("CODE Tester 1h")
		self.assertFalse(hasattr(part, "png"))
		calls, sent = self.deliver([part])
		self.assertEqual([c[1]["json"]["type"] for c in calls], ["text"])
		self.assertEqual(sent, [("Text", str(part))])

	def test_on_is_one_image_message_uploaded_and_sent_by_media_id(self):
		self.switch(True)
		[part] = self.ask("CODE Tester 1h")
		calls, sent = self.deliver([part])
		self.assertEqual([c[0].rsplit("/", 1)[1] for c in calls], ["media", "messages"])
		name, png, mime = calls[0][1]["files"]["file"]
		self.assertEqual((mime, Image.open(io.BytesIO(png)).width), ("image/png", 600))
		message = calls[1][1]["json"]
		self.assertEqual(message["type"], "image")
		self.assertEqual(message["image"]["id"], "media-1")
		self.assertNotIn("link", message["image"])
		code = self._codes()[0].code
		self.assertIn(f"Access code: {code}", message["image"]["caption"])
		self.assertIn("Show this QR or the code at the gate.", message["image"]["caption"])
		self.assertEqual([s[0] for s in sent], ["Image"])
		self.assertFalse(frappe.db.exists("File", {"file_name": ["like", "%access-code%"]}))  # never stored

	def test_each_request_is_its_own_picture(self):
		self.switch(True)
		parts = [self.ask(f"CODE Visitor{i} 1h")[0] for i in range(3)]
		self.assertEqual(len({p.doc.code for p in parts}), 3)
		calls, sent = self.deliver(parts)
		self.assertEqual([s[0] for s in sent], ["Image"] * 3)

	def test_upload_or_send_failure_still_delivers_the_text(self):
		self.switch(True)
		for kwargs in ({"upload_fails": True}, {"send_fails": True}):
			[part] = self.ask("CODE Tester 1h")
			before = frappe.db.count("Error Log")
			calls, sent = self.deliver([part], **kwargs)
			self.assertEqual(sent, [("Text", str(part))])
			self.assertEqual(calls[-1][1]["json"]["text"]["body"], str(part))
			self.assertGreater(frappe.db.count("Error Log"), before)

	def test_refusals_and_the_list_stay_text(self):
		self.switch(True)
		self.assertFalse(hasattr(self.ask("SPECIAL Plumbers 4 1d")[0], "png"))  # no special-code right
		self.assertFalse(hasattr(self.ask("CODE")[0], "png"))
		self.ask("CODE Tester 1h")
		self.assertFalse(hasattr(self.ask("CODES")[0], "png"))


class TestCardAndCaption(QrBase):
	def test_the_qr_holds_the_estate_abbreviation_and_code(self):
		self.assertEqual(qr.payload(self.company, "794253"), f"ESTAVO:{frappe.db.get_value('Company', self.company, 'abbr')}:794253")

	def test_special_caption_and_length_limit(self):
		self.unit.reload()
		self.unit.occupants[0].can_generate_special_codes = 1
		self.unit.save(ignore_permissions=True)
		doc = service.create_code(self.unit.name, "Plumbers", "Special", 1440, 4, requested_by=self.primary.name)
		text = qr.caption(doc)
		self.assertIn(doc.code, text)
		self.assertIn("4 of 4 uses remaining", text)
		self.assertIn("Valid until", text)
		self.assertLess(len(text), qr.CAPTION_LIMIT)
		doc.visitor = "x" * 2000
		long = qr.caption(doc)
		self.assertLessEqual(len(long), qr.CAPTION_LIMIT)
		self.assertIn(f"Access code: {doc.code}", long)
		self.assertTrue(qr.code_card(doc).startswith(b"\x89PNG"))

	def test_portal_card_has_the_same_words_without_the_whatsapp_line(self):
		doc = service.create_code(self.unit.name, "Ada", requested_by=self.primary.name)
		card = qr.portal_card(doc.name)
		self.assertTrue(card["image"].startswith("data:image/png;base64,"))
		self.assertIn(doc.code, card["text"])
		self.assertNotIn("Reply CODES", card["text"])


class TestMessageLog(QrBase):
	def process(self, text):
		log = webhook._record_inbound({"id": f"wamid.{frappe.generate_hash()}", "from": self.primary_phone, "type": "text", "text": {"body": text}})
		row = frappe._dict(contact=self.primary.name, customer=self.customer.name, whatsapp_verified=1)
		with patch.object(webhook, "resolve_active_occupant_row", return_value=row), \
			patch.object(webhook.optin, "is_opted_in", return_value=True), \
			patch.object(webhook.optin, "record_inbound"), \
			patch.object(client.requests, "post", return_value=ok({"id": "m", "messages": [{"id": "w"}]})):
			webhook._process_message(log)
		return frappe.db.get_value("WhatsApp Message Log", log, ["message_type", "reply_body"], as_dict=True)

	def tearDown(self):
		frappe.db.delete("WhatsApp Message Log", {"phone_number": self.primary_phone})
		frappe.db.commit()
		super().tearDown()

	def test_the_log_records_what_went_out(self):
		self.switch(True)
		image = self.process("CODE Tester 1h")
		self.assertEqual(image.message_type, "Image")
		self.assertIn("Access code:", image.reply_body)
		self.assertEqual(self.process("CODES").message_type, "Text")


class TestPortalPage(PagesBase):
	def render(self):
		from frappe.utils import set_request
		from frappe.website.serve import get_response_content

		data = page("access_codes")
		request = getattr(frappe.local, "request", None)
		try:
			set_request(method="GET", path="/my-estate/access-codes")
			frappe.local.form_dict = frappe._dict()
			return data, get_response_content("my-estate/access-codes")
		finally:
			frappe.local.request = request

	def test_qr_cards_only_while_the_switch_is_on(self):
		doc = service.create_code(self.unit.name, "Ada", requested_by=self.rita.name)
		set_estate_setting(self, self.company, send_code_qr_on_whatsapp=1)
		self.login(self.rita)
		data, html = self.render()
		self.assertTrue(data.qr_on)
		self.assertIn(f"Show QR for {doc.code}", html)
		self.assertIn('class="btn btn-primary qr-share"', html)
		self.assertIn(f'download="access-code-{doc.code}.png"', html)

		frappe.set_user("Administrator")
		set_estate_setting(self, self.company, send_code_qr_on_whatsapp=0)
		self.login(self.rita)
		data, html = self.render()
		self.assertNotIn("qr-share", html)
		self.assertNotIn("data:image/png", html)
		self.assertIn(doc.code, html)
