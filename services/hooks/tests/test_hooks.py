"""estavo-hooks (spec 4.1, 6, 9.4 payments): the public webhook listener, the internal API, the ledger. No network: a
fake Paystack and a fake site frontend."""

import datetime as dt
import hashlib
import hmac
import json
import pathlib
import sqlite3
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))      # services/hooks
sys.path.insert(0, str(HERE.parents[3]))      # the repo (estate_ops.licensing)

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from werkzeug.test import Client  # noqa: E402

from estate_ops.licensing import core, keys  # noqa: E402
from estavo_hooks import app as hooks_app  # noqa: E402
from estavo_hooks.config import Config  # noqa: E402
from estavo_hooks.paystack import Paystack  # noqa: E402

KEY = "sk_test_" + "x" * 40
PAYSTACK_IP, NPM_IP = "52.31.139.75", "172.30.0.9"
CF_EDGE = "172.70.1.20"  # an address inside Cloudflare's ranges: NPM's peer when the request came through Cloudflare
TODAY = dt.date(2027, 1, 10)


class FakeResponse:
	def __init__(self, status, body):
		self.status_code, self._body = status, body

	def json(self):
		return self._body


class FakePaystack:
	"""requests.Session stand-in: records calls, answers from a table."""

	def __init__(self):
		self.calls, self.verify = [], {}

	def request(self, method, url, params=None, timeout=None, headers=None, data=None):
		body = json.loads(data) if data else None
		self.calls.append((method, url.split("api.paystack.co")[-1], body, headers))
		path = url.split("api.paystack.co")[-1]
		if path == "/transaction/initialize":
			return FakeResponse(200, {"status": True, "data": {"authorization_url": "https://checkout.paystack.com/x", "access_code": "x", "reference": body["reference"]}})
		if path.startswith("/transaction/verify/"):
			ref = path.rsplit("/", 1)[1]
			return FakeResponse(200, {"status": True, "data": self.verify.get(ref, {"status": "abandoned", "reference": ref})})
		if path == "/refund":
			return FakeResponse(200, {"status": True, "data": {"status": "pending", "id": 7}})
		if method == "DELETE" and path.startswith("/dedicated_account/"):
			if path.endswith("/fail"):
				return FakeResponse(500, {"status": False, "message": "upstream error"})
			return FakeResponse(200, {"status": True, "data": {"id": int(path.rsplit("/", 1)[1]), "active": False}})
		if method == "POST" and path == "/dedicated_account":
			number = getattr(self, "next_dva_number", "9930000001")
			return FakeResponse(200, {"status": True, "data": {"id": 99, "account_number": number, "bank": {"name": "Wema Bank"}}})
		return FakeResponse(404, {"status": False, "message": "no route"})


class FakeSite:
	def __init__(self):
		self.posts = []

	def post(self, url, data=None, timeout=None, headers=None):
		self.posts.append((url, data, headers))
		return FakeResponse(200, {})


def tenant_yaml(tid, code, company, site):
	return (f"id: {tid}\ndisplay_name: {company}\nshort_code: {code}\ntenant_type: estate\nbench: billing-main\n"
	        f"site_name: {site}\nstatus: active\nstaging: true\ncompany:\n  name: {company}\npayments:\n  provider: paystack\n")


class HooksBase(unittest.TestCase):
	def setUp(self):
		self.tmp = pathlib.Path(tempfile.mkdtemp())
		for d in ("tenants", "licences", "secrets/sites", "data"):
			(self.tmp / d).mkdir(parents=True)
		(self.tmp / "tenants/alpha.yaml").write_text(tenant_yaml("alpha", "ALP", "Alpha Estate", "alpha.example.com"))
		(self.tmp / "tenants/beta.yaml").write_text(tenant_yaml("beta", "BET", "Beta Estate", "beta.example.com"))
		(self.tmp / "secrets/paystack_secret_key").write_text(KEY)
		(self.tmp / "secrets/sites/alpha.example.com.token").write_text("alpha-token-123")
		(self.tmp / "secrets/sites/beta.example.com.token").write_text("beta-token-456")
		self.cfg = Config(tenants_dir=self.tmp / "tenants", licences_dir=self.tmp / "licences", secrets_dir=self.tmp / "secrets",
		                  data_dir=self.tmp / "data", frontend="http://frontend:8080", trusted_proxies=(NPM_IP,))
		# a licence key of the test's own, valid licences for both tenants
		self.lkey = Ed25519PrivateKey.generate()
		self._keys = dict(keys.PUBLIC_KEYS)
		keys.PUBLIC_KEYS["test-1"] = core.public_key_b64(self.lkey)
		for tid, site in (("alpha", "alpha.example.com"), ("beta", "beta.example.com")):
			self.licence(tid, site, expiry="2027-12-31")
		self.fake = FakePaystack()
		self.site = FakeSite()
		self.h = hooks_app.Hooks(self.cfg, paystack=Paystack(self.cfg.paystack_key, session=self.fake), http=self.site, today=TODAY)
		self.h.ledger.set_subaccount("alpha", "ACCT_alpha", True)
		self.h.ledger.set_subaccount("beta", "ACCT_beta", False)
		self.public = Client(self.h.public_app)
		self.internal = Client(self.h.internal_app)

	def tearDown(self):
		keys.PUBLIC_KEYS.clear()
		keys.PUBLIC_KEYS.update(self._keys)

	def licence(self, tid, site, expiry, issued="2027-01-01T00:00:00Z", method="company"):
		payload = {"v": 1, "kid": "test-1", "serial": f"{tid}-{expiry}-{issued[:10]}", "tenant": tid, "site": site, "short_code": tid[:3].upper(), "method": method,
		           "mode": "term", "start": "2027-01-01", "expiry": expiry, "grace_weeks": 2, "issued_at": issued, "issuer": "test"}
		doc = core.sign(payload, self.lkey)
		folder = self.tmp / "licences" / tid
		folder.mkdir(exist_ok=True)
		(folder / f"{payload['serial']}.json").write_text(json.dumps(doc))

	# -- helpers --------------------------------------------------------------------------------------------------
	def webhook(self, payload, ip=PAYSTACK_IP, via_npm=False, key=KEY, sig=None, npm_peer=CF_EDGE):
		raw = json.dumps(payload).encode()
		sig = sig if sig is not None else hmac.new(key.encode(), raw, hashlib.sha512).hexdigest()
		headers = {"x-paystack-signature": sig, "Content-Type": "application/json"}
		remote = ip
		if via_npm:  # Cloudflare -> NPM -> hooks: NPM sets X-Real-IP to its own peer
			headers["CF-Connecting-IP"] = ip
			if npm_peer:
				headers["X-Real-IP"] = npm_peer
			remote = NPM_IP
		return self.public.post("/paystack/webhook", data=raw, headers=headers, environ_base={"REMOTE_ADDR": remote})

	def api(self, method, path, site="alpha.example.com", token="alpha-token-123", body=None):
		headers = {"X-Estavo-Site": site, "Authorization": f"Bearer {token}"}
		return getattr(self.internal, method)(path, json=body, headers=headers)

	def charge(self, ref, amount=100000, sub="ACCT_alpha", split=None):
		data = {"id": 1, "status": "success", "reference": ref, "amount": amount, "currency": "NGN", "fees": 1500,
		        "subaccount": {"subaccount_code": sub}}
		if split is not None:
			data["fees_split"] = split
		return {"event": "charge.success", "data": data}


class TestPublicListener(HooksBase):
	def test_only_the_webhook_path(self):
		for path, method in (("/", "get"), ("/v1/status", "get"), ("/paystack/webhook", "get"), ("/api/method/x", "post")):
			r = getattr(self.public, method)(path, environ_base={"REMOTE_ADDR": PAYSTACK_IP})
			self.assertEqual(r.status_code, 404, path)

	def test_good_event_is_stored_routed_and_forwarded(self):
		r = self.webhook(self.charge("ALP-U1-1", split={"paystack": 1500, "integration": 0, "subaccount": 98500}), via_npm=True)
		self.assertEqual(r.status_code, 200)
		ev = self.h.ledger.query("select * from events where valid = 1")
		self.assertEqual((len(ev), ev[0]["tenant"], ev[0]["forwarded"]), (1, "alpha", 1))
		url, body, headers = self.site.posts[0]
		self.assertEqual(headers["Host"], "alpha.example.com")
		expected = hmac.new(b"alpha-token-123", headers["X-Estavo-Timestamp"].encode() + b"." + body, hashlib.sha256).hexdigest()
		self.assertEqual(headers["X-Estavo-Signature"], expected)
		self.assertEqual(self.h.ledger.share("ALP-U1-1")["estate_share"], 98500)

	def test_non_paystack_ip_gets_404_and_nothing_valid(self):
		r = self.webhook(self.charge("ALP-U1-2"), ip="203.0.113.5")
		self.assertEqual(r.status_code, 404)
		r = self.webhook(self.charge("ALP-U1-2"), ip="203.0.113.5", via_npm=True)
		self.assertEqual(r.status_code, 404)
		self.assertFalse(self.h.ledger.query("select * from events where valid = 1"))
		self.assertFalse(self.site.posts)

	def test_forged_header_from_outside_npm_is_not_believed(self):
		raw = json.dumps(self.charge("ALP-U1-3")).encode()
		sig = hmac.new(KEY.encode(), raw, hashlib.sha512).hexdigest()
		r = self.public.post("/paystack/webhook", data=raw, headers={"x-paystack-signature": sig, "CF-Connecting-IP": PAYSTACK_IP},
		                     environ_base={"REMOTE_ADDR": "198.51.100.7"})
		self.assertEqual(r.status_code, 404)

	def test_through_npm_cf_connecting_ip_counts_only_when_npms_peer_is_cloudflare(self):
		"""Decision 4 (proxied): someone reaching NPM directly can send any CF-Connecting-IP; NPM's X-Real-IP says who they are."""
		self.assertEqual(self.webhook(self.charge("ALP-CF-1"), via_npm=True).status_code, 200)  # from a Cloudflare edge
		self.assertEqual(self.webhook(self.charge("ALP-CF-2"), via_npm=True, npm_peer="198.51.100.7").status_code, 404)  # forged
		self.assertEqual(self.webhook(self.charge("ALP-CF-3"), via_npm=True, npm_peer=None).status_code, 404)  # NPM without X-Real-IP
		self.assertEqual(self.webhook(self.charge("ALP-CF-4"), via_npm=True, npm_peer="2606:4700::6810:84e5").status_code, 200)  # IPv6 edge
		bad = self.h.ledger.query("select ip from events where valid = 0")
		self.assertEqual(sorted(r["ip"] for r in bad), ["172.30.0.9", "198.51.100.7"])  # judged by who really connected

	def test_x_real_ip_is_only_read_from_npm(self):
		raw = json.dumps(self.charge("ALP-CF-5")).encode()
		sig = hmac.new(KEY.encode(), raw, hashlib.sha512).hexdigest()
		r = self.public.post("/paystack/webhook", data=raw, headers={"x-paystack-signature": sig, "X-Real-IP": CF_EDGE, "CF-Connecting-IP": PAYSTACK_IP},
		                     environ_base={"REMOTE_ADDR": "198.51.100.8"})
		self.assertEqual(r.status_code, 404)

	def test_the_cloudflare_ranges_file_is_valid_and_complete(self):
		from estavo_hooks import config

		nets = config.load_cloudflare_ranges()
		self.assertGreaterEqual(len(nets), 20)
		self.assertIn("173.245.48.0/20", nets)
		self.assertIn("2606:4700::/32", nets)
		with self.assertRaises(ValueError):
			config.parse_ranges("173.245.48.0/20\nnot-a-network\n")

	def test_bad_signature_gets_404(self):
		r = self.webhook(self.charge("ALP-U1-4"), key="sk_test_wrong")
		self.assertEqual(r.status_code, 404)
		r = self.webhook(self.charge("ALP-U1-4"), sig="")
		self.assertEqual(r.status_code, 404)
		self.assertFalse(self.h.ledger.query("select * from events where valid = 1"))
		self.assertEqual(len(self.h.ledger.query("select * from events where valid = 0")), 2)

	def test_unknown_prefix_is_kept_not_forwarded(self):
		self.assertEqual(self.webhook(self.charge("ZZZ-U1-1")).status_code, 200)
		self.assertEqual(self.h.ledger.unrouted()[0]["reference"], "ZZZ-U1-1")
		self.assertFalse(self.site.posts)

	def test_wrong_subaccount_is_not_routed(self):
		self.webhook(self.charge("ALP-U1-5", sub="ACCT_beta"))
		self.assertEqual(len(self.h.ledger.unrouted()), 1)
		self.assertIsNone(self.h.ledger.share("ALP-U1-5"))

	def test_dva_payment_routed_by_account_number(self):
		self.h.ledger.add_dva("9930000001", "beta", "CUS_1", "Cust 1", "Wema Bank")
		payload = {"event": "charge.success", "data": {"id": 9, "status": "success", "reference": "T123456789", "amount": 5000, "currency": "NGN",
		           "authorization": {"receiver_bank_account_number": "9930000001"}, "subaccount": {"subaccount_code": "ACCT_beta"}}}
		self.webhook(payload)
		self.assertEqual(self.h.ledger.query("select tenant from events where valid = 1")[0]["tenant"], "beta")
		self.assertEqual(self.site.posts[0][2]["Host"], "beta.example.com")

	def test_forward_retried_when_site_was_down(self):
		class Down(FakeSite):
			def post(self, *a, **k):
				return FakeResponse(502, {})

		self.h.http = Down()
		self.webhook(self.charge("ALP-U1-6"))
		self.assertEqual(len(self.h.ledger.pending_forwards()), 1)
		self.h.http = self.site
		self.assertEqual(self.h.retry_forwards(), 1)
		self.assertFalse(self.h.ledger.pending_forwards())


class TestInternalApi(HooksBase):
	def test_site_must_authenticate(self):
		self.assertEqual(self.api("get", "/v1/status", token="wrong").status_code, 401)
		self.assertEqual(self.api("get", "/v1/status", token="beta-token-456").status_code, 401)  # beta's token for alpha
		self.assertEqual(self.api("get", "/v1/status").status_code, 200)

	def test_initialize_carries_subaccount_and_zero_charge(self):
		r = self.api("post", "/v1/initialize", body={"reference": "ALP-U1-10", "amount_kobo": 250000, "email": "a@example.com"})
		self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
		sent = self.fake.calls[-1][2]
		self.assertEqual((sent["subaccount"], sent["transaction_charge"], sent["bearer"]), ("ACCT_alpha", 0, "subaccount"))
		self.assertEqual(r.json["authorization_url"], "https://checkout.paystack.com/x")

	def test_company_paid_refuses_a_flexsource_share(self):
		r = self.api("post", "/v1/initialize", body={"reference": "ALP-U1-11", "amount_kobo": 250000, "email": "a@example.com", "flexsource_fee_kobo": 100})
		self.assertEqual(r.status_code, 400)

	def test_resident_paid_sends_the_fee(self):
		self.licence("alpha", "alpha.example.com", expiry="2027-12-31", issued="2027-01-05T00:00:00Z", method="resident") \
			if "resident" in core.METHODS else self.skipTest("resident-paid licences arrive with phase 3a")
		r = self.api("post", "/v1/initialize", body={"reference": "ALP-U1-12", "amount_kobo": 250000, "email": "a@example.com", "flexsource_fee_kobo": 5000})
		self.assertEqual(self.fake.calls[-1][2]["transaction_charge"], 5000, r.get_data(as_text=True))

	def test_foreign_prefix_refused(self):
		r = self.api("post", "/v1/initialize", body={"reference": "BET-U1-1", "amount_kobo": 1000, "email": "a@example.com"})
		self.assertEqual(r.status_code, 403)
		self.assertEqual(self.api("get", "/v1/verify/BET-U1-1").status_code, 403)
		self.assertEqual(self.api("get", "/v1/verify/ALPHA-U1-1").status_code, 403)  # ALP- never matches ALPHA-
		self.assertFalse(self.fake.calls)

	def test_licence_cutoff_refuses_new_sessions(self):
		self.h.today = dt.date(2027, 12, 26)  # expiry 31 Dec: cut-off from the 24th
		r = self.api("post", "/v1/initialize", body={"reference": "ALP-U1-13", "amount_kobo": 1000, "email": "a@example.com"})
		self.assertEqual((r.status_code, r.json["error"]), (409, "payments are closed for this estate's licence"))
		self.assertEqual(self.api("get", "/v1/verify/ALP-U1-13").status_code, 200)  # payments under way are still verified

	def test_no_licence_no_sessions(self):
		for f in (self.tmp / "licences/alpha").glob("*.json"):
			f.unlink()
		r = self.api("post", "/v1/initialize", body={"reference": "ALP-U1-14", "amount_kobo": 1000, "email": "a@example.com"})
		self.assertEqual(r.status_code, 409)

	def test_unverified_subaccount_blocks_live_payments_only(self):
		body = {"reference": "BET-U1-2", "amount_kobo": 1000, "email": "b@example.com"}
		self.assertEqual(self.api("post", "/v1/initialize", "beta.example.com", "beta-token-456", body).status_code, 200)  # test key
		(self.tmp / "secrets/paystack_secret_key").write_text("sk_live_" + "y" * 40)
		r = self.api("post", "/v1/initialize", "beta.example.com", "beta-token-456", dict(body, reference="BET-U1-3"))
		self.assertEqual((r.status_code, r.json["error"]), (409, "subaccount awaiting verification"))

	def test_verify_records_both_shares(self):
		self.fake.verify["ALP-U1-20"] = self.charge("ALP-U1-20", 100000, split={"paystack": 1500, "integration": 2000, "subaccount": 96500})["data"]
		r = self.api("get", "/v1/verify/ALP-U1-20")
		self.assertEqual(r.json["share"]["flexsource_share"], 2000)
		self.assertEqual(r.json["share"]["estate_share"], 96500)
		self.assertEqual(r.json["share"]["paystack_fee"], 1500)
		self.api("get", "/v1/verify/ALP-U1-20")  # once only
		self.assertEqual(self.h.ledger.totals("alpha")["n"], 1)

	def test_responses_never_carry_the_key(self):
		self.fake.verify["ALP-U1-21"] = self.charge("ALP-U1-21")["data"]
		for r in (self.api("get", "/v1/verify/ALP-U1-21"), self.api("get", "/v1/status"), self.internal.get("/health"),
		          self.api("post", "/v1/initialize", body={"reference": "ALP-U1-22", "amount_kobo": 1000, "email": "a@example.com"})):
			self.assertNotIn(KEY, r.get_data(as_text=True))

	def test_dva_off_until_paystack_confirms(self):
		self.assertEqual(self.api("post", "/v1/dva", body={"email": "a@example.com"}).status_code, 409)


class TestLedger(HooksBase):
	def test_append_only(self):
		self.h.ledger.record_shares("alpha", self.charge("ALP-U1-30")["data"])
		self.h.ledger.add_event(ip=PAYSTACK_IP, valid=True, event="charge.success", reference="ALP-U1-30", tenant="alpha", raw="{}")
		con = sqlite3.connect(self.h.ledger.path)
		for sql in ("update shares set amount = 1", "delete from shares", "delete from events", "update events set raw = 'x'", "update subaccounts set verified = 1",
		            "delete from subaccounts"):
			with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
				con.execute(sql)


if __name__ == "__main__":
	unittest.main()


class TestDvaFollowsTheLicence(HooksBase):
	"""Open decision 5 (Gabriel, 19 Dec): DVAs are deactivated at the licence payment cut-off and reactivated on renewal."""

	def setUp(self):
		super().setUp()
		self.h.ledger.add_dva("9930000001", "alpha", "CUS_1", "Cust 1", "Wema Bank", paystack_id="11", preferred_bank="wema-bank")
		self.h.ledger.add_dva("9930000002", "beta", "CUS_2", "Cust 2", "Wema Bank", paystack_id="22", preferred_bank="wema-bank")

	def calls(self, method):
		return [(m, p) for m, p, _, _ in self.fake.calls if m == method]

	def test_cutoff_deactivates_only_that_tenants_accounts_once(self):
		self.licence("beta", "beta.example.com", expiry="2028-12-31", issued="2027-06-01T00:00:00Z")  # beta renewed already
		self.h.today = dt.date(2027, 12, 26)  # alpha: expiry 31 Dec, cut-off from the 24th
		out = self.h.sync_dvas()
		self.assertEqual(out["deactivated"], ["9930000001"])
		self.assertEqual(self.calls("DELETE"), [("DELETE", "/dedicated_account/11")])
		self.assertEqual(self.h.ledger.dva_state("9930000001"), "deactivated")
		self.assertEqual(self.h.ledger.dva_state("9930000002"), "active")
		self.assertEqual(self.h.sync_dvas()["deactivated"], [])  # idempotent
		self.assertEqual(len(self.calls("DELETE")), 1)

	def test_money_still_arriving_after_deactivation_is_routed_and_recorded(self):
		self.h.today = dt.date(2027, 12, 26)
		self.h.sync_dvas()
		tenant, reason = self.h.route("charge.success", {"reference": "T123", "metadata": {"receiver_account_number": "9930000001"},
		                                                 "dedicated_account": {"account_number": "9930000001"}})
		self.assertEqual((tenant["id"], reason), ("alpha", "dva"))

	def test_renewal_reactivates_with_the_same_number(self):
		self.h.today = dt.date(2027, 12, 26)
		self.h.sync_dvas()
		self.licence("alpha", "alpha.example.com", expiry="2028-12-31", issued="2027-12-27T00:00:00Z")  # renewed
		self.fake.next_dva_number = "9930000001"
		out = self.h.sync_dvas()
		self.assertEqual(out["reactivated"], ["9930000001"])
		self.assertEqual(self.h.ledger.dva_state("9930000001"), "active")
		post = [b for m, p, b, _ in self.fake.calls if m == "POST" and p == "/dedicated_account"][-1]
		self.assertEqual(post, {"customer": "CUS_1", "preferred_bank": "wema-bank", "subaccount": "ACCT_alpha"})

	def test_renewal_with_a_new_number_replaces_the_old_and_the_site_gets_the_new_one(self):
		self.h.today = dt.date(2027, 12, 26)
		self.h.sync_dvas()
		self.licence("alpha", "alpha.example.com", expiry="2028-12-31", issued="2027-12-27T00:00:00Z")
		self.fake.next_dva_number = "9930000777"
		self.assertEqual(self.h.sync_dvas()["replaced"], [["9930000001", "9930000777"]])
		self.assertEqual(self.h.ledger.dva_state("9930000001"), "replaced")
		self.assertEqual(self.h.ledger.dva_state("9930000777"), "active")
		self.h.cfg.dva_enabled = True
		r = self.api("post", "/v1/dva", body={"customer": "Cust 1", "email": "a@example.com"})
		self.assertEqual(r.json["account_number"], "9930000777")

	def test_one_failure_does_not_stop_the_others_and_is_retried(self):
		self.h.ledger.add_dva("9930000003", "alpha", "CUS_3", "Cust 3", "Wema Bank", paystack_id="fail", preferred_bank="wema-bank")
		self.h.today = dt.date(2027, 12, 26)
		out = self.h.sync_dvas()
		self.assertEqual(out["deactivated"], ["9930000001", "9930000002"])  # both tenants are past the cut-off here
		self.assertEqual(len(out["errors"]), 1)
		self.assertEqual(self.h.ledger.dva_state("9930000003"), "active")  # not recorded as done: tried again next run


class TestPaystackClientErrors(unittest.TestCase):
	class OneAnswer:
		def __init__(self, status, body):
			self.answer = FakeResponse(status, body)

		def request(self, *a, **kw):
			return self.answer

	def call(self, status, body):
		from estavo_hooks.paystack import PaystackError
		client = Paystack(lambda: KEY, session=self.OneAnswer(status, body))
		with self.assertRaises(PaystackError) as caught:
			client.verify("ref")
		return caught.exception

	def test_a_403_keeps_paystacks_reason_and_mentions_the_whitelist(self):
		e = self.call(403, {"status": False, "message": "Sorry, We cannot add subaccount at the moment"})
		self.assertEqual(e.status, 403)
		self.assertIn("Sorry, We cannot add subaccount at the moment", str(e))
		self.assertIn("IP whitelist", str(e))
		self.assertNotIn(KEY, str(e))

	def test_other_errors_carry_paystacks_message(self):
		self.assertEqual(str(self.call(400, {"status": False, "message": "Transaction reference not found."})),
		                 "Transaction reference not found.")
