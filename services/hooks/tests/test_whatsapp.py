"""estavo-hooks as the Meta callback (spec 5): routing by number, unknown numbers, split POSTs, WABA-level events."""

import hashlib
import hmac
import json
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1]))

from test_hooks import HooksBase  # noqa: E402
from estavo_hooks import whatsapp  # noqa: E402

APP_SECRET = "meta-app-secret-for-tests"


def wa_block(number, waba, waba_id=None, test=True):
	out = f"whatsapp:\n  phone_number_id: \"{number}\"\n  waba: {waba}\n"
	if waba_id:
		out += f"  waba_id: \"{waba_id}\"\n"
	return out + ("  test_number: true\n" if test else "")


def message_change(number, text="HI"):
	return {"field": "messages", "value": {"messaging_product": "whatsapp", "metadata": {"phone_number_id": number},
		"messages": [{"from": "2348000000001", "id": "wamid.1", "type": "text", "text": {"body": text}}]}}


class WhatsAppRouting(HooksBase):
	def setUp(self):
		super().setUp()
		for tid, block in (("alpha", wa_block("1001", "flexsource", "9000")), ("beta", wa_block("2002", "estate", "9222"))):
			path = self.tmp / "tenants" / f"{tid}.yaml"
			path.write_text(path.read_text() + block)
		(self.tmp / "secrets/whatsapp_app_secret").write_text(APP_SECRET)
		(self.tmp / "secrets/whatsapp_verify_token").write_text("platform-verify")

	def post(self, payload, secret=APP_SECRET):
		raw = json.dumps(payload).encode()
		sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
		return raw, sig, self.public.post("/whatsapp/webhook", data=raw, headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})

	def forwarded_to(self):
		return [h["Host"] for _, _, h in self.site.posts]

	def test_meta_subscription_check(self):
		ok = self.public.get("/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=platform-verify&hub.challenge=42")
		self.assertEqual((ok.status_code, ok.get_data(as_text=True)), (200, "42"))
		bad = self.public.get("/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=nope&hub.challenge=42")
		self.assertEqual(bad.status_code, 403)
		(self.tmp / "secrets/whatsapp").mkdir()
		(self.tmp / "secrets/whatsapp/beta.verify_token").write_text("beta-verify")
		ok = self.public.get("/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=beta-verify&hub.challenge=7")
		self.assertEqual(ok.get_data(as_text=True), "7")

	def test_a_message_goes_to_the_tenant_whose_number_it_arrived_on_byte_for_byte(self):
		raw, sig, r = self.post({"object": "whatsapp_business_account", "entry": [{"id": "9222", "changes": [message_change("2002")]}]})
		self.assertEqual(r.status_code, 200)
		self.assertEqual(self.forwarded_to(), ["beta.example.com"])
		url, data, headers = self.site.posts[0]
		self.assertTrue(url.endswith(whatsapp.SITE_PATH))
		self.assertEqual(data, raw)
		self.assertEqual(headers["X-Hub-Signature-256"], sig)

	def test_a_bad_signature_is_refused_and_nothing_forwarded(self):
		_, _, r = self.post({"entry": [{"id": "9222", "changes": [message_change("2002")]}]}, secret="wrong")
		self.assertEqual(r.status_code, 403)
		self.assertEqual(self.site.posts, [])
		self.assertEqual(self.h.ledger.query("select valid, reason from wa_events"), [{"valid": 0, "reason": "bad signature"}])

	def test_an_unknown_number_is_logged_dropped_and_answered_200(self):
		_, _, r = self.post({"entry": [{"id": "9000", "changes": [message_change("3003")]}]})
		self.assertEqual(r.status_code, 200)
		self.assertEqual(self.site.posts, [])
		row = self.h.ledger.query("select tenants, dropped from wa_events")[0]
		self.assertEqual(json.loads(row["tenants"]), [])
		self.assertEqual(json.loads(row["dropped"]), ["unknown number 3003: messages"])

	def claim(self, tid, number_id, number=None):
		path = self.tmp / "tenants" / f"{tid}.yaml"
		text = path.read_text().replace('phone_number_id: "2002"', f'phone_number_id: "{number_id}"')
		if number:
			text += f'  phone_number: "{number}"\n'
		path.write_text(text)

	def test_hooks_refuses_a_routing_table_where_two_tenants_claim_one_id(self):
		self.claim("beta", "1001")  # beta now claims alpha's phone_number_id
		with self.assertLogs("estavo_hooks.whatsapp", "ERROR"):
			_, _, r = self.post({"entry": [{"id": "9000", "changes": [message_change("1001")]}]})
		self.assertEqual(r.status_code, 200)
		self.assertEqual(self.site.posts, [])  # routed to nobody
		row = self.h.ledger.query("select dropped from wa_events")[0]
		self.assertEqual(json.loads(row["dropped"]), ["number 1001 claimed by several tenants (alpha, beta): messages"])
		self.assertEqual(whatsapp.number_conflicts(self.h.cfg), {"id:1001": ["alpha", "beta"]})

	def test_hooks_refuses_two_ids_with_the_same_phone_number(self):
		path = self.tmp / "tenants" / "alpha.yaml"
		path.write_text(path.read_text() + '  phone_number: "+2347070000939"\n')
		self.claim("beta", "2002", "+234 707 000 0939")  # same number, written differently, a different id
		self.post({"entry": [{"id": "9000", "changes": [message_change("1001"), message_change("2002")]}]})
		self.assertEqual(self.site.posts, [])
		self.assertEqual(whatsapp.number_conflicts(self.h.cfg), {"number:+2347070000939": ["alpha", "beta"]})

	def test_a_post_for_two_tenants_reaches_each_of_them_once(self):
		self.post({"entry": [{"id": "9000", "changes": [message_change("1001"), message_change("2002")]},
			{"id": "9000", "changes": [message_change("1001", "BALANCE")]}]})
		self.assertEqual(sorted(self.forwarded_to()), ["alpha.example.com", "beta.example.com"])

	def test_waba_events_go_to_the_estate_that_owns_the_waba_or_stay_at_platform_level(self):
		status = {"field": "message_template_status_update", "value": {"event": "APPROVED", "message_template_name": "estavo_x"}}
		self.post({"entry": [{"id": "9222", "changes": [status]}]})
		self.assertEqual(self.forwarded_to(), ["beta.example.com"])  # the estate's own WABA
		self.site.posts.clear()
		self.post({"entry": [{"id": "9000", "changes": [status]}]})
		self.assertEqual(self.site.posts, [])  # Flexsource's shared pool: platform level
		row = self.h.ledger.query("select platform from wa_events order by id desc limit 1")[0]
		self.assertEqual(json.loads(row["platform"]), ["message_template_status_update"])
		self.post({"entry": [{"id": "5555", "changes": [status]}]})
		row = self.h.ledger.query("select dropped from wa_events order by id desc limit 1")[0]
		self.assertEqual(json.loads(row["dropped"]), ["unknown WABA 5555: message_template_status_update"])

	def test_a_failed_forward_is_retried(self):
		class Down:
			posts = []

			def post(self, *a, **kw):
				import requests

				raise requests.ConnectionError()

		self.h.whatsapp.http = Down()
		self.post({"entry": [{"id": "9222", "changes": [message_change("2002")]}]})
		self.assertEqual(len(self.h.ledger.pending_wa_forwards()), 1)
		self.h.whatsapp.http = self.site
		self.assertEqual(self.h.whatsapp.retry_forwards(), 1)
		self.assertEqual(self.h.ledger.pending_wa_forwards(), [])
		self.assertEqual(self.forwarded_to(), ["beta.example.com"])

	def test_the_stored_event_is_append_only(self):
		self.post({"entry": [{"id": "9222", "changes": [message_change("2002")]}]})
		import sqlite3

		with self.assertRaises(sqlite3.DatabaseError):
			self.h.ledger._write("update wa_events set raw = 'x'")


if __name__ == "__main__":
	unittest.main()
