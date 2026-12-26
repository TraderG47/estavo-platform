"""WhatsApp per tenant on the site (spec 5): email-only without a number, only its own number's changes, template
sets per estate, the shared template pool left to the platform."""

import hashlib
import hmac
import json
from unittest.mock import patch

import frappe

from estate_ops.whatsapp import channel, client, notify, template_api, webhook
from estate_ops.whatsapp.test_notification_rules import TMPL, RulesBase

DT = template_api.DOCTYPE


class ChannelBase(RulesBase):
	def conf(self, **values):
		p = patch.dict(frappe.local.conf, values)
		p.start()
		self.addCleanup(p.stop)

	def send(self):
		with patch(TMPL) as tmpl, patch.object(frappe, "sendmail") as mail:
			result = notify.send("invoice_issued", self.company, self.rita.name, ["X", "1", "2"], auto=False,
				subject="Invoice", email_body="<p>Invoice</p>", reference=("Sales Invoice", f"T-{frappe.generate_hash(length=6)}"))
		return result, tmpl.call_args_list, mail.call_args_list


class TestEmailOnly(ChannelBase):
	def test_a_site_with_a_number_sends_by_whatsapp(self):
		self.conf(estavo_whatsapp=1)
		frappe.db.set_value("Contact", self.rita.name, "mobile_no", "08030000001")
		with patch("estate_ops.whatsapp.optin.is_opted_in", return_value=True):
			result, tmpl, _ = self.send()
		self.assertEqual(result["whatsapp"], "sent")
		self.assertEqual(len(tmpl), 1)

	def test_a_site_without_a_number_sends_only_email_and_logs_no_missing_template(self):
		self.conf(estavo_whatsapp=0)
		frappe.db.set_value("Contact", self.rita.name, "mobile_no", "08030000001")
		frappe.db.set_value("Estate Settings", self.company, "wa_template_payment_receipt", "")
		with patch("estate_ops.whatsapp.optin.is_opted_in", return_value=True):
			result, tmpl, mail = self.send()
		self.assertEqual((result["whatsapp"], result["email"]), ("none", "sent"))
		self.assertEqual(tmpl, [])
		self.assertEqual(len(mail), 1)
		self.assertFalse(notify.template_missing(self.company, "payment_receipt"))
		self.assertEqual(notify.messages_without_template(self.company), [])

	def test_no_path_sends_by_whatsapp_on_an_email_only_site(self):
		self.conf(estavo_whatsapp=0, whatsapp_access_token="t" * 30, whatsapp_phone_number_id="1001")
		with patch("requests.post") as post:
			for call in (lambda: client.send_text_message("2348030000001", "hi", reply=True),
					lambda: client.send_template_message("2348030000001", "estavo_x", []),
					lambda: client.upload_media("/dev/null", "x.pdf")):
				with self.assertRaises(channel.WhatsAppOff):
					call()
		post.assert_not_called()


class TestWebhookOwnNumber(ChannelBase):
	SECRET = "app-secret-for-tests"

	def deliver(self, payload):
		raw = json.dumps(payload).encode()
		sig = "sha256=" + hmac.new(self.SECRET.encode(), raw, hashlib.sha256).hexdigest()
		frappe.local.request = frappe._dict(method="POST", get_data=lambda cache=True: raw, headers={"X-Hub-Signature-256": sig})
		try:
			with patch.object(frappe, "enqueue") as enqueue:
				webhook._handle_incoming()
		finally:
			frappe.local.request = None
		return enqueue.call_args_list

	def message(self, number, mid):
		return {"field": "messages", "value": {"metadata": {"phone_number_id": number},
			"messages": [{"from": "2348030000009", "id": mid, "type": "text", "text": {"body": "HI"}}]}}

	def test_only_changes_for_this_estates_number_are_taken(self):
		self.conf(estavo_whatsapp=1, whatsapp_phone_number_id="1001", whatsapp_app_secret=self.SECRET)
		mine, theirs = f"wamid.mine.{frappe.generate_hash(length=8)}", f"wamid.theirs.{frappe.generate_hash(length=8)}"
		self.deliver({"entry": [{"id": "9000", "changes": [self.message("1001", mine), self.message("2002", theirs)]}]})
		self.assertTrue(frappe.db.exists("WhatsApp Message Log", {"message_id": mine}))
		self.assertFalse(frappe.db.exists("WhatsApp Message Log", {"message_id": theirs}))

	def test_an_email_only_site_takes_nothing(self):
		self.conf(estavo_whatsapp=0, whatsapp_app_secret=self.SECRET)
		mid = f"wamid.off.{frappe.generate_hash(length=8)}"
		self.deliver({"entry": [{"id": "9000", "changes": [self.message("1001", mid)]}]})
		self.assertFalse(frappe.db.exists("WhatsApp Message Log", {"message_id": mid}))

	def test_a_template_event_on_the_estates_own_waba_refreshes_statuses(self):
		status = {"field": "message_template_status_update", "value": {"event": "APPROVED"}}
		self.conf(estavo_whatsapp=1, whatsapp_phone_number_id="1001", whatsapp_business_account_id="9222",
			whatsapp_waba="estate", whatsapp_app_secret=self.SECRET)
		calls = self.deliver({"entry": [{"id": "9222", "changes": [status]}]})
		self.assertEqual([c.args[0] for c in calls], ["estate_ops.whatsapp.template_api.sync_statuses"])
		self.conf(whatsapp_waba="flexsource")
		self.assertEqual(self.deliver({"entry": [{"id": "9222", "changes": [status]}]}), [])


class TestTemplateSets(ChannelBase):
	def approve(self, *names):
		template_api.ensure_rows()
		for name in names:
			frappe.db.set_value(DT, name, {"status": "APPROVED", "category": "UTILITY"})

	def blank(self):
		for t in template_api.TEMPLATES:
			frappe.db.set_value("Estate Settings", self.company, t["field"], "")

	def test_a_rental_estate_is_seeded_from_the_rental_set_only(self):
		self.blank()
		self.approve("estavo_invoice_issued", "estavo_levy_notice")
		template_api.seed_mapping(self.company, "rental")
		self.assertEqual(frappe.db.get_value("Estate Settings", self.company, "wa_template_set"), "rental")
		self.assertEqual(frappe.db.get_value("Estate Settings", self.company, "wa_template_invoice_issued"), "estavo_invoice_issued")
		self.assertFalse(frappe.db.get_value("Estate Settings", self.company, "wa_template_levy_notice"))
		template_api.fill_settings(frappe.get_doc(DT, "estavo_levy_notice"))  # a later approval: still not in its set
		self.assertFalse(frappe.db.get_value("Estate Settings", self.company, "wa_template_levy_notice"))

	def test_an_estates_mapping_stays_its_own_after_seeding(self):
		self.blank()
		self.approve("estavo_invoice_issued")
		template_api.seed_mapping(self.company, "estate")
		frappe.db.set_value("Estate Settings", self.company, "wa_template_invoice_issued", "our_own_invoice")
		with patch.dict(template_api.STARTER_KEYS, {"estate": frozenset()}):  # a later release changes the starter set
			template_api.fill_settings(frappe.get_doc(DT, "estavo_invoice_issued"))
		template_api.fill_settings(frappe.get_doc(DT, "estavo_invoice_issued"))
		self.assertEqual(frappe.db.get_value("Estate Settings", self.company, "wa_template_invoice_issued"), "our_own_invoice")

	def test_the_shared_pool_is_never_changed_from_an_estate_site(self):
		self.conf(whatsapp_waba="flexsource", whatsapp_business_account_id="9000", whatsapp_access_token="t" * 30)
		with patch("requests.post") as post, patch("requests.delete") as delete:
			with self.assertRaises(template_api.SharedPool):
				template_api.submit_all()
			with self.assertRaises(template_api.SharedPool):
				template_api.delete_remote("estavo_invoice_issued")
		post.assert_not_called()
		delete.assert_not_called()


class TestPortalWording(ChannelBase):
	def test_an_email_only_portal_never_tells_a_resident_to_use_whatsapp(self):
		from estate_ops.portal import brand

		self.conf(estavo_whatsapp=0)
		context = frappe._dict()
		brand.website_icons(context)
		self.assertIs(context["whatsapp_on"], False)
		root = frappe.get_app_path("estate_ops", "www")
		for page in ("my-estate/profile.html", "my-estate/paylink.html", "gate/index.html"):
			with open(f"{root}/{page}") as f:
				source = f.read()
			start = source.index("{% if whatsapp_on is not defined or whatsapp_on %}")
			end = source.index("{% endif %}", start) + len("{% endif %}")
			snippet = source[start:end]
			self.assertNotIn("WhatsApp", frappe.render_template(snippet, {"whatsapp_on": False}), page)
			self.assertIn("WhatsApp", frappe.render_template(snippet, {"whatsapp_on": True}), page)
