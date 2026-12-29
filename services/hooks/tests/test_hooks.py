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
TODAY = dt.date(2027, 1, 10)


class FakeResponse:
	def __init__(self, status, body):
		self.status_code, self._body = status, body

	def json(self):
		return self._body


class FakePaystack:
	"""requests.Session stand-in: records calls, answers from a table."""

	def __init__(self):
		self.calls, self.verify, self.txns = [], {}, []

	def request(self, method, url, params=None, timeout=None, headers=None, data=None):
		body = json.loads(data) if data else None
		self.calls.append((method, url.split("api.paystack.co")[-1], body, headers))
		if url.split("api.paystack.co")[-1] == "/transaction" and method == "GET":  # the list used by paystack-reconcile (one page)
			self.listed = dict(params or {})
			return FakeResponse(200, {"status": True, "data": list(self.txns)})
		path = url.split("api.paystack.co")[-1]
		if path == "/transaction/initialize":
			return FakeResponse(200, {"status": True, "data": {"authorization_url": "https://checkout.paystack.com/x", "access_code": "x", "reference": body["reference"]}})
		if path == "/charge" and body.get("bank_transfer") is not None:
			if getattr(self, "charge_refused", None):
				return FakeResponse(200, {"status": True, "data": {"status": "failed", "display_text": self.charge_refused, "reference": body["reference"]}})
			return FakeResponse(200, {"status": True, "message": "Charge attempted", "data": {
				"reference": body["reference"], "status": "pending_bank_transfer", "display_text": "Please make a transfer to the account specified",
				"account_name": "PAYSTACK CHECKOUT", "account_number": "1260482864", "bank": {"slug": "test-bank", "name": "Test Bank", "id": 24},
				"account_expires_at": body["bank_transfer"].get("account_expires_at") or "2026-12-20T09:08:10.714Z", "amount": body["amount"]}})
		if path.startswith("/transaction/verify/"):
			ref = path.rsplit("/", 1)[1]
			if getattr(self, "refuse_key", None):
				return FakeResponse(self.refuse_key, {"status": False, "message": "Invalid key"})
			if ref not in self.verify and "KEYCHECK" in ref:
				return FakeResponse(400, {"status": False, "message": "Transaction reference not found."})
			return FakeResponse(200, {"status": True, "data": self.verify.get(ref, {"status": "abandoned", "reference": ref})})
		if path == "/refund":
			return FakeResponse(200, {"status": True, "data": {"status": "pending", "id": 7}})
		if method == "DELETE" and path.startswith("/dedicated_account/"):
			if path.endswith("/fail"):
				return FakeResponse(500, {"status": False, "message": "upstream error"})
			return FakeResponse(200, {"status": True, "data": {"id": int(path.rsplit("/", 1)[1]), "active": False}})
		if path == "/split" and method == "POST":
			if getattr(self, "split_refused", None):
				return FakeResponse(400, {"status": False, "message": self.split_refused})
			self.splits = getattr(self, "splits", 0) + 1
			return FakeResponse(200, {"status": True, "message": "Split created", "data": {"id": 700 + self.splits, "split_code": f"SPL_test{self.splits}", "name": body["name"]}})
		if path.startswith("/split/") and method == "PUT":
			return FakeResponse(200, {"status": True, "message": "Split group updated", "data": {"active": False}})
		if method == "GET" and path == "/bank/resolve":
			if getattr(self, "resolve_fails", None):
				return FakeResponse(422, {"status": False, "message": "Could not resolve account name. Check parameters or try again."})
			return FakeResponse(200, {"status": True, "data": {"account_number": "0123456789", "account_name": "ALPHA ESTATE RESIDENTS ASSOCIATION"}})
		if method == "GET" and path == "/bank":
			self.bank_calls = getattr(self, "bank_calls", 0) + 1
			return FakeResponse(200, {"status": True, "data": [{"name": "Access Bank", "code": "044"}, {"name": "Guaranty Trust Bank", "code": "058"}, {"name": "no code"}]})
		if method == "POST" and path == "/subaccount":
			self.subs = getattr(self, "subs", 0) + 1
			return FakeResponse(200, {"status": True, "data": {"subaccount_code": f"ACCT_bld{self.subs}", "is_verified": False}})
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
		(self.tmp / "secrets/paystack-test.env").write_text(f"PAYSTACK_SECRET_KEY={KEY}\n")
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
		clients = {env: Paystack(lambda env=env: self.cfg.paystack_key(env), session=self.fake) for env in ("test", "live")}
		self.h = hooks_app.Hooks(self.cfg, paystack=clients, http=self.site, today=TODAY)
		self.h.ledger.set_subaccount("alpha", "ACCT_alpha", True)
		self.h.ledger.set_subaccount("beta", "ACCT_beta", False)
		self.vat(registered=False)  # most tests are about the credit's own arithmetic; the VAT tests switch it on
		self.public = Client(self.h.public_app)
		self.internal = Client(self.h.internal_app)

	def vat(self, registered=True, inclusive=False, rate=7.5, tax_id=None, since="2000-01-01"):
		"""Flexsource's VAT settings as the test needs them, in force from the day given (a later row of the same day wins)."""
		import json as _json
		for key, value in (("vat_registered", registered), ("prices_include_vat", inclusive), ("vat_rate", rate)):
			self.h.ledger.add_platform_setting(key, _json.dumps(value), since, "test", "test setup")
		if tax_id:
			self.h.ledger.add_platform_setting("flexsource_tax_id", _json.dumps(tax_id), since, "test", "test setup")

	def tearDown(self):
		keys.PUBLIC_KEYS.clear()
		keys.PUBLIC_KEYS.update(self._keys)

	def licence(self, tid, site, expiry, issued="2027-01-01T00:00:00Z", method="company", plan=None, terms=None):
		payload = {"v": 1, "kid": "test-1", "serial": f"{tid}-{expiry}-{issued[:10]}", "tenant": tid, "site": site, "short_code": tid[:3].upper(), "method": method,
		           "mode": "term", "start": "2027-01-01", "expiry": expiry, "grace_weeks": 2, "issued_at": issued, "issuer": "test"}
		if plan in ("flow", "perpetual"):  # no expiry: the credit (Flow) or the maintenance date (Own) drives grace and hold
			payload.update(mode="perpetual", expiry=None, plan=plan, terms=terms)
		elif plan == "annual":  # a term of term_months from the start (2027-01-01)
			payload.update(plan="annual", terms=terms)
		doc = core.sign(payload, self.lkey)
		folder = self.tmp / "licences" / tid
		folder.mkdir(exist_ok=True)
		(folder / f"{payload['serial']}.json").write_text(json.dumps(doc))

	# -- helpers --------------------------------------------------------------------------------------------------
	LIVE_KEY = "sk_live_" + "L" * 40

	def go_live(self, tid, with_key=True):
		"""Put a test tenant on live (the hooks tests write their own registry, so the validator's rule does not apply)."""
		f = self.tmp / f"tenants/{tid}.yaml"
		f.write_text(f.read_text() + "  environment: live\n")
		if with_key:
			(self.tmp / "secrets/paystack-live.env").write_text(f"PAYSTACK_SECRET_KEY={self.LIVE_KEY}\n")
		self.h._loaded = 0

	def webhook(self, payload, ip=PAYSTACK_IP, via_npm=False, key=KEY, sig=None, path="/paystack/webhook/test"):
		raw = json.dumps(payload).encode()
		sig = sig if sig is not None else hmac.new(key.encode(), raw, hashlib.sha512).hexdigest()
		headers = {"x-paystack-signature": sig, "Content-Type": "application/json"}
		remote = ip
		if via_npm:  # Cloudflare -> NPM -> hooks: Cloudflare sets CF-Connecting-IP; the VPS firewall admits only Cloudflare
			headers["CF-Connecting-IP"] = ip
			remote = NPM_IP
		return self.public.post(path, data=raw, headers=headers, environ_base={"REMOTE_ADDR": remote})

	def api(self, method, path, site="alpha.example.com", token="alpha-token-123", body=None, account_env="sandbox"):
		headers = {"X-Estavo-Site": site, "Authorization": f"Bearer {token}"}
		if path == "/v1/initialize" and body is not None and account_env is not None and "account_environment" not in body:
			body = dict(body, account_environment=account_env)  # the site always says which environment its account is on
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
		expected = hmac.new(b"alpha-token-123", headers["X-Estavo-Timestamp"].encode() + b".test." + body, hashlib.sha256).hexdigest()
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
		r = self.public.post("/paystack/webhook/test", data=raw, headers={"x-paystack-signature": sig, "CF-Connecting-IP": PAYSTACK_IP},
		                     environ_base={"REMOTE_ADDR": "198.51.100.7"})
		self.assertEqual(r.status_code, 404)

	def test_through_npm_cf_connecting_ip_is_the_source(self):
		"""Decision 4: the webcontrol VPS firewall admits only Cloudflare to NPM, so CF-Connecting-IP from NPM is trusted."""
		self.assertEqual(self.webhook(self.charge("ALP-CF-1"), via_npm=True).status_code, 200)
		self.assertEqual(self.webhook(self.charge("ALP-CF-2"), ip="198.51.100.7", via_npm=True).status_code, 404)  # not Paystack
		raw = json.dumps(self.charge("ALP-CF-3")).encode()
		sig = hmac.new(KEY.encode(), raw, hashlib.sha512).hexdigest()
		r = self.public.post("/paystack/webhook/test", data=raw, headers={"x-paystack-signature": sig},  # NPM without the header
		                     environ_base={"REMOTE_ADDR": NPM_IP})
		self.assertEqual(r.status_code, 404)
		bad = self.h.ledger.query("select ip from events where valid = 0")
		self.assertEqual(sorted(r["ip"] for r in bad), ["172.30.0.9", "198.51.100.7"])

	def test_x_real_ip_is_ignored(self):
		"""Only CF-Connecting-IP from NPM counts; an X-Real-IP header never names the source."""
		raw = json.dumps(self.charge("ALP-CF-5")).encode()
		sig = hmac.new(KEY.encode(), raw, hashlib.sha512).hexdigest()
		r = self.public.post("/paystack/webhook/test", data=raw, headers={"x-paystack-signature": sig, "X-Real-IP": PAYSTACK_IP},
		                     environ_base={"REMOTE_ADDR": NPM_IP})
		self.assertEqual(r.status_code, 404)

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

	def test_no_site_can_name_flexsources_share_of_a_payment(self):
		"""Flexsource's share is worked out by estavo-hooks from the licence (the sweep), never sent by a site: without this, a
		site could ask for any part of a client's payment to land in the main account (Paystack's no-escrow rule, 23 Dec)."""
		for path in ("/v1/initialize", "/v1/transfer"):
			for fee in (1, 100, 5000):
				with self.subTest(path=path, fee=fee):
					r = self.api("post", path, body={"reference": "ALP-U1-11", "amount_kobo": 250000, "email": "a@example.com", "flexsource_fee_kobo": fee, "account_environment": "sandbox"})
					self.assertEqual(r.status_code, 400)
					self.assertIn("set by estavo-hooks", r.get_json()["error"])
		self.assertEqual([c for c in self.fake.calls if c[1] in ("/transaction/initialize", "/charge")], [])
		if "resident" in core.METHODS:  # a resident-method licence changes nothing
			self.licence("alpha", "alpha.example.com", expiry="2027-12-31", issued="2027-01-05T00:00:00Z", method="resident")
			r = self.api("post", "/v1/initialize", body={"reference": "ALP-U1-12", "amount_kobo": 250000, "email": "a@example.com", "flexsource_fee_kobo": 5000})
			self.assertEqual(r.status_code, 400)

	def test_foreign_prefix_refused(self):
		r = self.api("post", "/v1/initialize", body={"reference": "BET-U1-1", "amount_kobo": 1000, "email": "a@example.com"})
		self.assertEqual(r.status_code, 403)
		self.assertEqual(self.api("get", "/v1/verify/BET-U1-1").status_code, 403)
		self.assertEqual(self.api("get", "/v1/verify/ALPHA-U1-1").status_code, 403)  # ALP- never matches ALPHA-
		self.assertFalse(self.fake.calls)

	def test_a_lapsed_licence_never_refuses_a_new_session(self):
		"""26 Dec (Gabriel): residents' online payment stays open in the cut-off, in grace and on hold."""
		for n, day in enumerate((dt.date(2027, 12, 26), dt.date(2028, 1, 5), dt.date(2028, 6, 1))):  # expiry 31 Dec 2027
			with self.subTest(day=day):
				self.h.today = day
				r = self.api("post", "/v1/initialize", body={"reference": f"ALP-U1-13{n}", "amount_kobo": 1000, "email": "a@example.com"})
				self.assertNotEqual(r.status_code, 409, r.json)

	def test_no_licence_does_not_refuse_a_session_either(self):
		"""26 Dec (Gabriel): a licence never closes residents' payment, and a missing licence copy is no different."""
		for f in (self.tmp / "licences/alpha").glob("*.json"):
			f.unlink()
		r = self.api("post", "/v1/initialize", body={"reference": "ALP-U1-14", "amount_kobo": 1000, "email": "a@example.com"})
		self.assertNotEqual(r.status_code, 409, r.json)

	def test_unverified_subaccount_blocks_live_payments_only(self):
		body = {"reference": "BET-U1-2", "amount_kobo": 1000, "email": "b@example.com"}
		self.assertEqual(self.api("post", "/v1/initialize", "beta.example.com", "beta-token-456", body).status_code, 200)  # test
		self.go_live("beta")
		self.h.ledger.set_subaccount("beta", "ACCT_beta_live", False, environment="live")
		r = self.api("post", "/v1/initialize", "beta.example.com", "beta-token-456", dict(body, reference="BET-U1-3"), account_env="live")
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

	def deactivated_before(self, *numbers):
		"""An account an earlier version deactivated at the cut-off."""
		for n in numbers:
			self.h.ledger.set_dva_state(n, "alpha" if n == "9930000001" else "beta", "deactivated", "licence cutoff")

	def test_a_lapsed_licence_deactivates_no_account_at_any_stage(self):
		for day in (dt.date(2027, 12, 26), dt.date(2028, 1, 5), dt.date(2028, 6, 1)):  # cut-off, grace, hold of alpha
			with self.subTest(day=day):
				self.h.today = day
				self.assertEqual(self.h.sync_dvas()["deactivated"], [])
		self.assertEqual(self.calls("DELETE"), [])
		self.assertEqual(self.h.ledger.dva_state("9930000001"), "active")

	def test_money_still_arriving_on_an_old_deactivated_account_is_routed_and_recorded(self):
		self.deactivated_before("9930000001")
		tenant, reason = self.h.route("charge.success", {"reference": "T123", "metadata": {"receiver_account_number": "9930000001"},
		                                                 "dedicated_account": {"account_number": "9930000001"}})
		self.assertEqual((tenant["id"], reason), ("alpha", "dva"))

	def test_an_account_deactivated_earlier_is_reactivated_with_the_same_number(self):
		self.deactivated_before("9930000001")
		self.h.today = dt.date(2027, 12, 26)
		self.fake.next_dva_number = "9930000001"
		out = self.h.sync_dvas()
		self.assertEqual(out["reactivated"], ["9930000001"])
		self.assertEqual(self.h.ledger.dva_state("9930000001"), "active")
		post = [b for m, p, b, _ in self.fake.calls if m == "POST" and p == "/dedicated_account"][-1]
		self.assertEqual(post, {"customer": "CUS_1", "preferred_bank": "wema-bank", "subaccount": "ACCT_alpha"})

	def test_reactivation_with_a_new_number_replaces_the_old_and_the_site_gets_the_new_one(self):
		self.deactivated_before("9930000001")
		self.h.today = dt.date(2027, 12, 26)
		self.fake.next_dva_number = "9930000777"
		self.assertEqual(self.h.sync_dvas()["replaced"], [["9930000001", "9930000777"]])
		self.assertEqual(self.h.ledger.dva_state("9930000001"), "replaced")
		self.assertEqual(self.h.ledger.dva_state("9930000777"), "active")
		self.h.cfg.dva_enabled = True
		r = self.api("post", "/v1/dva", body={"customer": "Cust 1", "email": "a@example.com"})
		self.assertEqual(r.json["account_number"], "9930000777")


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


class TestSelfTest(HooksBase):
	"""The "Test Paystack" button (spec 6, phase 3b): key, environment, webhook URL and a signed self-test through NPM."""

	def setUp(self):
		super().setUp()
		self.sent = []

		def through_npm(url, raw, headers, source="41.184.231.151"):  # billing-main's own egress, seen via Cloudflare and NPM
			self.sent.append((url, raw, headers))
			path = url.split("hooks.flexsourceltd.com", 1)[1]
			return self.public.post(path, data=raw, headers={**headers, "CF-Connecting-IP": source}, environ_base={"REMOTE_ADDR": NPM_IP})

		self.h.sender = through_npm

	def selftest(self, send=True, account="sandbox", site="alpha.example.com", token="alpha-token-123"):
		r = self.api("post", "/v1/selftest", site=site, token=token, body={"account_environment": account, "send_webhook": send})
		self.assertEqual(r.status_code, 200)
		return r.get_json()

	def by_name(self, out):
		return {c["name"]: c for c in out["checks"]}

	def test_every_check_passes_through_the_public_path_and_nothing_is_posted(self):
		out = self.selftest()
		self.assertTrue(out["ok"], out)
		checks = self.by_name(out)
		self.assertEqual(out["webhook_url"], "https://hooks.flexsourceltd.com/paystack/webhook/test")
		self.assertIn("accepted the secret key", checks["key"]["detail"])
		self.assertIn("41.184.231.151", checks["webhook ip"]["detail"])
		self.assertIn("would be refused", checks["webhook ip"]["detail"])
		self.assertTrue(all(checks[n]["ok"] for n in ("webhook path", "webhook signature", "webhook environment", "webhook not posted")))
		self.assertEqual(self.sent[0][0], "https://hooks.flexsourceltd.com/paystack/webhook/test")
		self.assertEqual(self.site.posts, [])  # never forwarded to any site
		self.assertEqual(self.h.ledger.pending_forwards(), [])
		self.assertEqual(self.h.ledger.unrouted(), [])
		self.assertEqual(self.h.ledger.query("select count(*) n from shares")[0]["n"], 0)
		self.assertNotIn(KEY, json.dumps(out))

	def test_without_send_only_the_key_environment_and_url_are_checked(self):
		out = self.selftest(send=False)
		self.assertEqual(sorted(self.by_name(out)), ["environment", "key", "webhook url"])
		self.assertEqual(self.sent, [])

	def test_a_refused_key_is_reported_in_plain_words_and_nothing_is_sent(self):
		self.fake.refuse_key = 401
		out = self.selftest()
		self.assertFalse(out["ok"])
		self.assertIn("did not accept the key", self.by_name(out)["key"]["detail"])
		self.assertFalse(self.by_name(out)["test webhook"]["ok"])
		self.assertEqual(self.sent, [])

	def test_an_environment_mismatch_is_refused(self):
		out = self.selftest(account="live")
		self.assertFalse(self.by_name(out)["environment"]["ok"])
		self.assertIn("refused", self.by_name(out)["environment"]["detail"])
		self.assertEqual(self.sent, [])
		live_key = "sk_live_" + "y" * 40
		(self.tmp / "secrets/paystack-test.env").write_text(f"PAYSTACK_SECRET_KEY={live_key}\n")
		out = self.selftest()
		self.assertFalse(self.by_name(out)["key"]["ok"])  # a live key in the test file: refused
		self.assertIn("holds a live key", self.by_name(out)["key"]["detail"])
		self.assertNotIn(live_key, json.dumps(out))

	def test_a_non_paystack_source_still_gets_the_404_when_no_self_test_is_open(self):
		raw = json.dumps({"event": "charge.success", "data": {"reference": "SELFTEST-x", "metadata": {"estavo_self_test": "x"}}}).encode()
		sig = hmac.new(KEY.encode(), raw, hashlib.sha512).hexdigest()
		r = self.public.post("/paystack/webhook/test", data=raw, headers={"x-paystack-signature": sig, "CF-Connecting-IP": "198.51.100.9"},
		                     environ_base={"REMOTE_ADDR": NPM_IP})
		self.assertEqual(r.status_code, 404)

	def test_a_self_test_with_an_unknown_used_or_expired_nonce_gets_the_404(self):
		self.selftest()
		url, raw, headers = self.sent[0]
		r = self.public.post("/paystack/webhook/test", data=raw, headers={**headers, "CF-Connecting-IP": "41.184.231.151"},
		                     environ_base={"REMOTE_ADDR": NPM_IP})
		self.assertEqual(r.status_code, 404)  # the nonce was used once already
		self.h.ledger.open_self_test("old-nonce", "alpha", "test")
		self.h.ledger.SELF_TEST_SECONDS = -1  # every open nonce has expired
		raw2 = json.dumps({"event": "charge.success", "data": {"reference": "SELFTEST-old-nonce", "metadata": {"estavo_self_test": "old-nonce"}}}).encode()
		sig2 = hmac.new(KEY.encode(), raw2, hashlib.sha512).hexdigest()
		r = self.public.post("/paystack/webhook/test", data=raw2, headers={"x-paystack-signature": sig2, "CF-Connecting-IP": "41.184.231.151"},
		                     environ_base={"REMOTE_ADDR": NPM_IP})
		self.assertEqual(r.status_code, 404)

	def test_while_a_self_test_is_open_an_unsigned_or_ordinary_event_from_outside_is_still_refused(self):
		self.h.ledger.open_self_test("open-1", "alpha", "test")
		ordinary = self.charge("ALP-OUT-1")
		r = self.webhook(ordinary, ip="198.51.100.9", via_npm=True)
		self.assertEqual(r.status_code, 404)
		r = self.webhook({"event": "charge.success", "data": {"reference": "SELFTEST-open-1", "metadata": {"estavo_self_test": "open-1"}}},
		                 ip="198.51.100.9", via_npm=True, sig="0" * 128)
		self.assertEqual(r.status_code, 404)
		self.assertEqual(self.site.posts, [])

	def test_a_self_test_from_a_paystack_address_is_still_never_routed(self):
		self.h.ledger.open_self_test("open-2", "alpha", "test")
		r = self.webhook({"event": "charge.success", "data": {"reference": "SELFTEST-open-2", "status": "success",
		                  "metadata": {"estavo_self_test": "open-2"}}})
		self.assertEqual(r.status_code, 200)
		self.assertEqual(self.site.posts, [])
		self.assertIn("one of Paystack's addresses", json.dumps(self.h.ledger.self_test_result("open-2")))

	def test_when_the_public_path_never_reaches_the_listener_the_report_says_so(self):
		self.h.sender = lambda url, raw, headers: FakeResponse(525, {})
		out = self.selftest()
		self.assertFalse(out["ok"])
		self.assertIn("never reached", self.by_name(out)["test webhook"]["detail"])

	def test_only_an_authenticated_site_may_run_it(self):
		r = self.api("post", "/v1/selftest", token="wrong", body={"send_webhook": True})
		self.assertEqual(r.status_code, 401)
		self.assertEqual(self.sent, [])


class TestNoSubaccountWhileKycPending(HooksBase):
	"""Test payments without a subaccount (spec 6, phase 3b): staging + flag + test only, and the record says so."""

	def setUp(self):
		super().setUp()
		self.write_gamma()
		(self.tmp / "secrets/sites/gamma.example.com.token").write_text("gamma-token-789")
		self.licence("gamma", "gamma.example.com", expiry="2027-12-31")
		self.h._loaded = 0

	def write_gamma(self, flag=True, staging=True, environment="test"):
		text = tenant_yaml("gamma", "GAM", "Gamma Estate", "gamma.example.com").replace("staging: true", f"staging: {str(staging).lower()}")
		text += (f"  environment: {environment}\n" if environment else "") + ("  allow_no_subaccount: true\n" if flag else "")
		(self.tmp / "tenants/gamma.yaml").write_text(text)
		self.h._loaded = 0

	def init(self, ref="GAM-0001", account_env="sandbox"):
		return self.api("post", "/v1/initialize", site="gamma.example.com", token="gamma-token-789", account_env=account_env,
		                body={"reference": ref, "amount_kobo": 1010900, "email": "a@example.com", "flexsource_fee_kobo": 0})

	def sent_init(self):
		return [c for c in self.fake.calls if c[1] == "/transaction/initialize"][-1][2]

	def test_a_staging_tenant_with_the_flag_pays_on_the_main_account_and_the_record_says_so(self):
		r = self.init()
		self.assertEqual(r.status_code, 200, r.get_json())
		self.assertEqual(r.get_json()["split_note"], "split skipped (no subaccount, test)")
		body = self.sent_init()
		self.assertNotIn("subaccount", body)
		self.assertNotIn("transaction_charge", body)
		self.assertNotIn("bearer", body)
		self.assertEqual(body["metadata"]["estavo_split"], "skipped")
		# its webhook: routed by prefix, forwarded, both shares recorded with the note
		data = {"id": 5, "status": "success", "reference": "GAM-0001", "amount": 1010900, "currency": "NGN", "fees": 15163,
		        "metadata": body["metadata"]}
		self.assertEqual(self.webhook({"event": "charge.success", "data": data}).status_code, 200)
		self.assertEqual(len(self.site.posts), 1)
		share = self.h.ledger.share("GAM-0001")
		self.assertEqual((share["flexsource_share"], share["estate_share"], share["subaccount"]), (0, 1010900 - 15163, ""))
		self.assertEqual(share["note"], "split skipped (no subaccount, test)")

	def test_refused_without_the_flag_off_staging_on_live_or_with_a_live_key(self):
		(self.tmp / "secrets/paystack-live.env").write_text(f"PAYSTACK_SECRET_KEY={self.LIVE_KEY}")
		for kwargs in ({"flag": False}, {"staging": False}, {"environment": "live"}):
			self.write_gamma(**kwargs)
			r = self.init(account_env="live" if kwargs.get("environment") == "live" else "sandbox")
			self.assertEqual(r.status_code, 409, kwargs)
			self.assertIn("no Paystack subaccount", r.get_json()["error"])
		self.write_gamma()
		(self.tmp / "secrets/paystack-test.env").write_text("PAYSTACK_SECRET_KEY=sk_live_" + "z" * 40)
		r = self.init()
		self.assertEqual(r.status_code, 503)  # the test key file holds a live key: nothing runs on it
		self.assertIn("other environment", r.get_json()["error"])

	def test_once_a_subaccount_exists_the_split_is_used_whatever_the_flag(self):
		self.h.ledger.set_subaccount("gamma", "ACCT_gamma", True)
		r = self.init()
		self.assertEqual(r.status_code, 200)
		self.assertIsNone(r.get_json()["split_note"])
		self.assertEqual(self.sent_init()["subaccount"], "ACCT_gamma")

	def test_no_dedicated_account_without_a_subaccount(self):
		self.cfg.dva_enabled = True
		r = self.api("post", "/v1/dva", site="gamma.example.com", token="gamma-token-789", body={"customer": "C1", "email": "a@example.com"})
		self.assertEqual(r.status_code, 409)
		self.assertIn("needs the estate's Paystack subaccount", r.get_json()["error"])

	def test_status_reports_the_mode(self):
		r = self.api("get", "/v1/status", site="gamma.example.com", token="gamma-token-789")
		self.assertTrue(r.get_json()["no_subaccount_test"])
		r = self.api("get", "/v1/status")  # alpha has a subaccount
		self.assertFalse(r.get_json()["no_subaccount_test"])

	def test_an_existing_ledger_gains_the_note_column(self):
		import sqlite3

		path = self.tmp / "old.sqlite"
		c = sqlite3.connect(path)
		c.execute("create table shares (reference text primary key, tenant text not null, txn_id text, currency text, amount integer not null, "
		          "paystack_fee integer not null, flexsource_share integer not null, estate_share integer not null, subaccount text, paid_at text, "
		          "recorded_at real not null)")
		c.execute("insert into shares values ('OLD-1','alpha','1','NGN',100,1,0,99,'ACCT_alpha','',0)")
		c.commit()
		c.close()
		ledger = hooks_app.Ledger(path)
		self.assertEqual(ledger.share("OLD-1")["note"], None)
		self.assertEqual(ledger.share("OLD-1")["estate_share"], 99)


class TestBuildingPayee(HooksBase):
	"""Rentals R1b: one Paystack subaccount per building per environment, set through the bank's own account name, changes logged with a reason."""
	HOLDER = "ALPHA ESTATE RESIDENTS ASSOCIATION"

	def save(self, building="Block A", number="0123456789", name=None, **extra):
		return self.api("post", "/v1/payee", body={"building": building, "bank_code": "044", "account_number": number, "confirmed_name": name or self.HOLDER, **extra})

	def test_the_bank_list_comes_from_paystack_once_and_has_no_nameless_entries(self):
		r = self.api("get", "/v1/banks")
		self.assertEqual(r.json["banks"], [{"name": "Access Bank", "code": "044"}, {"name": "Guaranty Trust Bank", "code": "058"}])
		self.api("get", "/v1/banks")
		self.assertEqual(self.fake.bank_calls, 1)

	def test_a_lookup_returns_the_banks_name_and_creates_nothing(self):
		r = self.api("post", "/v1/payee/lookup", body={"bank_code": "044", "account_number": "0123456789"})
		self.assertEqual((r.status_code, r.json["account_name"], r.json["account"]), (200, self.HOLDER, "******6789"))
		self.assertFalse([c for c in self.fake.calls if c[1] == "/subaccount"])

	def test_a_bad_bank_or_number_is_refused_before_the_bank_is_asked(self):
		for body in ({"bank_code": "x", "account_number": "0123456789"}, {"bank_code": "044", "account_number": "12345"}, {}):
			with self.subTest(body=body):
				self.assertEqual(self.api("post", "/v1/payee/lookup", body=body).status_code, 400)
		self.assertFalse([c for c in self.fake.calls if c[1] == "/bank/resolve"])

	def test_an_account_the_bank_cannot_resolve_is_refused(self):
		self.fake.resolve_fails = True
		self.assertEqual(self.save().status_code, 422)

	def test_the_payee_is_made_only_when_the_confirmed_name_is_the_banks_name(self):
		wrong = self.save(name="SOMEONE ELSE LTD")
		self.assertEqual(wrong.status_code, 409)
		self.assertIn(self.HOLDER, wrong.json["error"])
		self.assertFalse([c for c in self.fake.calls if c[1] == "/subaccount"])
		ok = self.save(name="alpha estate  residents association.", by="admin@example.com")  # case, spaces and punctuation do not matter
		self.assertEqual(ok.status_code, 200, ok.get_data(as_text=True))
		self.assertEqual((ok.json["payee"]["account_name"], ok.json["payee"]["account"], ok.json["changed"]), (self.HOLDER, "******6789", False))
		self.assertNotIn("0123456789", ok.get_data(as_text=True))  # the full number never goes back to a site
		self.assertEqual(self.fake.calls[-1][2]["percentage_charge"], 0)

	def test_one_current_payee_per_building_and_each_building_has_its_own(self):
		self.save("Block A")
		other = self.save("Block B")
		a, b = (self.h.ledger.building_payee("alpha", x, "test") for x in ("Block A", "Block B"))
		self.assertNotEqual(a["code"], b["code"])
		self.assertEqual(self.h.ledger.building_payee("beta", "Block A", "test"), None)  # another client's building of the same name

	def test_the_same_account_again_is_refused_and_a_change_needs_a_reason(self):
		self.save()
		self.assertEqual(self.save().status_code, 409)
		self.assertEqual(self.save(number="0999999999").status_code, 400)  # no reason
		r = self.save(number="0999999999", reason="the association changed banks", by="admin@example.com")
		self.assertEqual((r.status_code, r.json["changed"]), (200, True))
		now = self.h.ledger.building_payee("alpha", "Block A", "test")
		self.assertEqual(now["account_number"], "0999999999")

	def test_a_change_makes_a_new_subaccount_and_keeps_the_whole_history(self):
		self.save()
		old = self.h.ledger.building_payee("alpha", "Block A", "test")["code"]
		self.save(number="0999999999", reason="new bank")
		hist = self.api("get", "/v1/payee/Block A").json
		self.assertEqual(len(hist["history"]), 2)
		self.assertNotEqual(self.h.ledger.building_payee("alpha", "Block A", "test")["code"], old)  # payments already started keep their own code
		self.assertEqual(hist["history"][1]["reason"], "new bank")
		self.assertNotIn("0123456789", json.dumps(hist))

	def test_the_record_is_append_only(self):
		self.save()
		import sqlite3
		for sql in ("update building_payees set status='disabled'", "delete from building_payees"):
			with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
				self.h.ledger._write(sql, ())

	def test_test_and_live_payees_are_kept_apart(self):
		self.save()
		self.assertIsNone(self.h.ledger.building_payee("alpha", "Block A", "live"))

	def test_no_site_reaches_another_clients_payee_and_the_console_never_reaches_this(self):
		self.save()
		self.assertEqual(self.api("get", "/v1/payee/Block A", site="beta.example.com", token="beta-token-456").json["payee"], None)
		self.assertEqual(self.api("get", "/v1/payee/Block A", token="wrong").status_code, 401)


class TestRentGoesToTheBuildingsPayee(HooksBase):
	"""Rentals R3c: a rent payment is started with its building's payee subaccount, taken from this ledger, never the estate's own and never one a site names."""
	HOLDER = "ALPHA ESTATE RESIDENTS ASSOCIATION"

	def set_payee(self, building="Block A", number="0123456789", **extra):
		r = self.api("post", "/v1/payee", body={"building": building, "bank_code": "044", "account_number": number, "confirmed_name": self.HOLDER, **extra})
		self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
		return self.h.ledger.building_payee("alpha", building, "test")["code"]

	def start(self, ref="ALP-R-1", path="/v1/initialize", **extra):
		body = {"reference": ref, "amount_kobo": 1_200_000, "email": "a@example.com", "payee_building": "Block A", "account_environment": "sandbox", **extra}
		if path == "/v1/transfer":
			body["expires_at"] = "2026-12-24T10:00:00Z"
		return self.api("post", path, body=body)

	def sent(self, path="/transaction/initialize"):
		return [c for c in self.fake.calls if c[1] == path][-1][2]

	def test_a_card_payment_uses_the_payees_subaccount_not_the_estates(self):
		code = self.set_payee()
		r = self.start()
		self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
		sent = self.sent()
		self.assertEqual((sent["subaccount"], sent["transaction_charge"], sent["bearer"]), (code, 0, "subaccount"))
		self.assertNotEqual(sent["subaccount"], "ACCT_alpha")
		self.assertEqual(sent["metadata"]["estavo_payee_building"], "Block A")
		self.assertEqual(self.h.ledger.rent_payment("ALP-R-1")["code"], code)

	def test_a_transfer_uses_it_too(self):
		code = self.set_payee()
		r = self.start("ALP-R-2", path="/v1/transfer")
		self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
		self.assertEqual(self.sent("/charge")["subaccount"], code)

	def test_a_building_without_a_payee_cannot_be_paid_online_and_nothing_is_sent_to_paystack(self):
		r = self.start()
		self.assertEqual(r.status_code, 409)
		self.assertIn("no payee", r.json["error"])
		self.assertEqual([c for c in self.fake.calls if c[1] in ("/transaction/initialize", "/charge")], [])
		self.assertIsNone(self.h.ledger.rent_payment("ALP-R-1"))

	def test_a_site_cannot_name_a_subaccount_of_its_own(self):
		code = self.set_payee()
		self.start(subaccount="ACCT_evil", subaccount_code="ACCT_evil", payee_code="ACCT_evil")
		self.assertEqual(self.sent()["subaccount"], code)
		self.assertNotIn("ACCT_evil", json.dumps(self.sent()))

	def test_another_clients_building_of_the_same_name_is_not_reachable(self):
		self.set_payee()
		r = self.api("post", "/v1/initialize", site="beta.example.com", token="beta-token-456", body={"reference": "BET-R-1", "amount_kobo": 1000, "email": "a@example.com", "payee_building": "Block A"})
		self.assertEqual(r.status_code, 409)

	def test_a_live_payee_still_awaiting_verification_is_refused(self):
		self.go_live("beta")
		self.h.ledger.add_building_payee("beta", "Block A", "live", "ACCT_bld_live", False, "044", "0123456789", "BETA ESTATE", "set", "admin")
		body = {"reference": "BET-R-3", "amount_kobo": 1000, "email": "b@example.com", "payee_building": "Block A"}
		r = self.api("post", "/v1/initialize", "beta.example.com", "beta-token-456", body, account_env="live")
		self.assertEqual((r.status_code, r.json["error"]), (409, "the building's payee account is awaiting verification"))
		self.h.ledger.add_building_payee("beta", "Block A", "live", "ACCT_bld_live2", True, "044", "0123456789", "BETA ESTATE", "verified", "admin")
		r = self.api("post", "/v1/initialize", "beta.example.com", "beta-token-456", dict(body, reference="BET-R-4"), account_env="live")
		self.assertEqual(r.status_code, 200, r.get_data(as_text=True))

	def test_verify_accepts_the_payees_subaccount_for_a_rent_payment_and_the_estates_for_nothing_else(self):
		code = self.set_payee()
		self.start()
		self.fake.verify["ALP-R-1"] = {"status": "success", "reference": "ALP-R-1", "amount": 1_200_000, "currency": "NGN", "subaccount": {"subaccount_code": code}}
		self.assertEqual(self.api("get", "/v1/verify/ALP-R-1").status_code, 200)
		self.fake.verify["ALP-R-1"] = {"status": "success", "reference": "ALP-R-1", "amount": 1_200_000, "currency": "NGN", "subaccount": {"subaccount_code": "ACCT_alpha"}}
		self.assertEqual(self.api("get", "/v1/verify/ALP-R-1").status_code, 409)  # a rent payment paid into the estate's own subaccount is refused
		self.fake.verify["ALP-U1-9"] = {"status": "success", "reference": "ALP-U1-9", "amount": 1000, "subaccount": {"subaccount_code": code}}
		self.assertEqual(self.api("get", "/v1/verify/ALP-U1-9").status_code, 409)  # and an ordinary payment into a building's payee is refused

	def test_a_change_of_payee_never_moves_a_payment_already_started(self):
		old = self.set_payee()
		self.start()
		new = self.set_payee(number="0999999999", reason="the association changed banks")
		self.assertNotEqual(old, new)
		self.fake.verify["ALP-R-1"] = {"status": "success", "reference": "ALP-R-1", "amount": 1_200_000, "currency": "NGN", "subaccount": {"subaccount_code": old}}
		self.assertEqual(self.api("get", "/v1/verify/ALP-R-1").status_code, 200)
		self.start("ALP-R-4")
		self.assertEqual(self.sent()["subaccount"], new)

	def test_the_sweep_group_of_a_rent_payment_pays_the_building_and_only_the_share_falls_to_the_main_account(self):
		code = self.set_payee()
		self.licence("alpha", "alpha.example.com", None, issued="2027-02-01T00:00:00Z", plan="flow", terms={**core.default_terms("flow"), "licensed_units": 20, "unit_price": 1000, "onboarding_fee": 0})
		r = self.start("ALP-R-6", amount_kobo=1_000_000)
		self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
		share = r.json["sweep_kobo"]
		group = [c for c in self.fake.calls if c[1] == "/split" and c[0] == "POST"][-1][2]["subaccounts"]
		self.assertTrue(share)
		self.assertEqual(group, [{"subaccount": code, "share": 1_000_000 - share}])  # the payee gets the rest; the main account gets the share and nothing else
		self.assertNotIn("subaccount", self.sent())

	def test_the_record_is_append_only(self):
		import sqlite3

		self.set_payee()
		self.start()
		for sql in ("update rent_payments set code='x'", "delete from rent_payments"):
			with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
				self.h.ledger._write(sql, ())


class TestWhatIsInForceIsShownAsOfTheDaySet(HooksBase):
	"""The platform-settings view (CLI, console action and console screen): a key that applies from the day it was set is shown from that day, not from the
	1st of the month; the VAT keys keep the next-month rule. (Gabriel, 27 Dec: the bank details were set on the 26th and showed as empty.)"""
	DAY_SET = "2027-01-05"  # mid-month; TODAY (2027-01-10) is after it, the 1st of the month is before it
	FROM_THE_DAY_SET = {"flexsource_tax_id": "TIN-1234567", "bank_name": "Test Bank Plc", "bank_account_name": "TEST ACCOUNT LTD", "bank_account_number": "1111111111",
	                    "wa_rate_utility": "0.01", "wa_rate_authentication": "0.02", "wa_rate_marketing": "0.03", "wa_rate_service": "0.04", "usd_ngn_rate": "1500"}

	def snap(self, today=TODAY):
		from estavo_hooks import platform_settings as ps
		return ps.snapshot(self.h.ledger, today.replace(day=1), today)["in_force"]

	def set(self, key, value, today=TODAY, effective=None):
		from estavo_hooks import platform_settings as ps
		return ps.set_setting(self.h.ledger, key, value, effective_from=effective or dt.date.fromisoformat(self.DAY_SET), today=today, by="gabriel", reason="test")

	def test_each_key_that_applies_from_the_day_set_is_shown_from_that_day(self):
		for key, value in self.FROM_THE_DAY_SET.items():
			with self.subTest(key=key):
				self.set(key, value)
				self.assertEqual(str(self.snap()[key]), value)

	def test_before_the_day_set_it_is_not_in_force_yet(self):
		self.set("bank_name", "Test Bank Plc")
		self.assertIsNone(self.snap(dt.date(2027, 1, 4))["bank_name"])
		self.assertEqual(self.snap(dt.date(2027, 1, 5))["bank_name"], "Test Bank Plc")

	def test_the_bank_box_and_the_view_agree(self):
		from estavo_hooks import platform_settings as ps
		for key in ("bank_name", "bank_account_name", "bank_account_number"):
			self.set(key, self.FROM_THE_DAY_SET[key])
		box = ps.bank_details(self.h.ledger, TODAY)
		view = self.snap()
		self.assertEqual((box["bank"], box["account_name"], box["account_number"]), (view["bank_name"], view["bank_account_name"], view["bank_account_number"]))

	def test_the_vat_keys_keep_the_next_month_rule(self):
		from estavo_hooks import platform_settings as ps
		today = dt.date(2027, 1, 10)
		for key, value in (("vat_rate", "10"), ("vat_registered", "true"), ("prices_include_vat", "true")):
			with self.subTest(key=key):
				with self.assertRaises(ps.SettingError):
					self.set(key, value, today=today, effective=dt.date(2027, 1, 15))  # not this month
				self.set(key, value, today=today, effective=dt.date(2027, 2, 1))
		january, february = self.snap(today), self.snap(dt.date(2027, 2, 1))
		self.assertEqual((january["rate"], january["registered"], january["inclusive"]), (7.5, False, False))  # what was in force for January
		self.assertEqual((february["rate"], february["registered"], february["inclusive"]), (10, True, True))

	def test_a_change_that_changes_nothing_is_refused(self):
		from estavo_hooks import platform_settings as ps
		today = dt.date(2027, 1, 10)
		first = dt.date(2027, 2, 1)
		for key, same in (("vat_registered", "false"), ("prices_include_vat", "false"), ("vat_rate", "7.5")):  # the three the test setup has put in force
			with self.subTest(key=key), self.assertRaisesRegex(ps.SettingError, "nothing to change"):
				self.set(key, same, today=today, effective=first)
		self.set("bank_name", "GTBANK")
		with self.assertRaisesRegex(ps.SettingError, "already GTBANK"):
			self.set("bank_name", "GTBANK", effective=dt.date(2027, 1, 20))
		self.set("bank_name", "ZENITH", effective=dt.date(2027, 1, 20))  # a real change is taken
		with self.assertRaisesRegex(ps.SettingError, "nothing to change"):
			self.set("bank_name", "ZENITH", effective=dt.date(2027, 3, 1))
		self.set("bank_name", "GTBANK", effective=dt.date(2027, 3, 1))  # changing back later is a change

	def test_a_change_is_compared_with_what_will_be_in_force_on_its_day_not_today(self):
		from estavo_hooks import platform_settings as ps
		today = dt.date(2027, 1, 10)
		self.set("vat_rate", "10", today=today, effective=dt.date(2027, 2, 1))  # takes over in February
		with self.assertRaisesRegex(ps.SettingError, "nothing to change"):
			self.set("vat_rate", "10", today=today, effective=dt.date(2027, 3, 1))  # already what February onwards says
		self.set("vat_rate", "7.5", today=today, effective=dt.date(2027, 3, 1))  # back to today's value, in March: a change

	def test_the_view_lists_every_setting_with_its_day_and_without_json_quotes(self):
		from estavo_hooks import platform_settings as ps
		self.set("bank_name", "GTBANK")
		self.set("usd_ngn_rate", "1500")
		snap = ps.snapshot(self.h.ledger, TODAY.replace(day=1), TODAY)
		rows = {r["key"]: r for r in snap["rows"]}
		self.assertEqual(set(rows), set(ps.KEYS))  # the bank settings, the rates and the dollar rate are all listed
		self.assertEqual((rows["bank_name"]["value"], rows["bank_name"]["since"]), ("GTBANK", self.DAY_SET))
		self.assertEqual(rows["usd_ngn_rate"]["value"], "1500")
		self.assertEqual(rows["wa_rate_utility"]["value"], "not set")
		self.assertEqual(rows["vat_registered"]["value"], "no")
		history = {h["key"]: h["value"] for h in snap["history"]}
		self.assertEqual(history["bank_name"], "GTBANK")  # not "\"GTBANK\""
		text = ps.plain_text(snap, TODAY)
		self.assertIn("GTBANK", text)
		self.assertNotIn('"GTBANK"', text)

	def test_every_setting_entry_records_the_person_who_ran_it(self):
		import os
		from unittest import mock

		from estavo_hooks import cli
		with mock.patch.dict(os.environ, {"ESTAVO_OPERATOR": "gabriel"}):
			cli.run(self.h, ["platform-setting", "bank_name", "Test Bank Plc", "--reason", "test", "--effective", self.DAY_SET])
		row = self.h.ledger.platform_setting_rows("bank_name")[-1]
		self.assertEqual(row["by"], "gabriel")  # not "frappe", the user inside the container
		with mock.patch.dict(os.environ, {"ESTAVO_OPERATOR": "gabriel"}):
			cli.run(self.h, ["platform-setting", "usd_ngn_rate", "1500", "--reason", "test", "--effective", self.DAY_SET, "--by", "someone-else"])
		self.assertEqual(self.h.ledger.platform_setting_rows("usd_ngn_rate")[-1]["by"], "someone-else")  # an explicit --by still wins


class TestTestAndLiveApart(HooksBase):
	"""Spec 6, phase 3b step 3: two keys, two paths, per-environment objects, and no event crossing over."""

	def test_key_files_and_the_wrong_kind_of_key(self):
		from estavo_hooks import config

		self.assertEqual(config.parse_key_file("# a comment\n\nPAYSTACK_SECRET_KEY='sk_test_abc'\n"), "sk_test_abc")
		self.assertEqual(config.parse_key_file("export PAYSTACK_SECRET_KEY=sk_live_abc"), "sk_live_abc")
		self.assertEqual(config.parse_key_file("sk_test_bare\n"), "sk_test_bare")
		self.assertEqual(self.cfg.key_statuses(), {"test": "ok", "live": "none"})
		(self.tmp / "secrets/paystack-live.env").write_text(f"PAYSTACK_SECRET_KEY={KEY}")  # a test key as the live key
		self.assertEqual(self.cfg.key_status("live"), "mismatch")
		self.assertEqual(self.cfg.paystack_key("live"), "")
		(self.tmp / "secrets/paystack-test.env").write_text(f"PAYSTACK_SECRET_KEY={self.LIVE_KEY}")  # a live key as the test key
		self.assertEqual(self.cfg.key_status("test"), "mismatch")
		self.assertEqual(self.cfg.paystack_key("test"), "")

	def test_the_phase_3_file_counts_as_the_test_key_only(self):
		(self.tmp / "secrets/paystack-test.env").unlink()
		(self.tmp / "secrets/paystack_secret_key").write_text(KEY)
		self.assertEqual((self.cfg.key_status("test"), self.cfg.paystack_key("test")), ("ok", KEY))
		self.assertEqual(self.cfg.key_status("live"), "none")
		(self.tmp / "secrets/paystack_secret_key").write_text(self.LIVE_KEY)
		self.assertEqual(self.cfg.key_status("test"), "mismatch")

	def test_the_phase_3_path_is_retired(self):
		self.assertEqual(self.webhook(self.charge("ALP-R-1"), path="/paystack/webhook").status_code, 404)
		self.assertEqual(self.site.posts, [])

	def test_each_path_verifies_with_its_own_key_only(self):
		self.go_live("alpha")
		self.h.ledger.set_subaccount("alpha", "ACCT_alpha_live", True, environment="live")
		live = self.charge("ALP-L-1", sub="ACCT_alpha_live")
		self.assertEqual(self.webhook(live, path="/paystack/webhook/live", key=KEY).status_code, 404)  # test-signed, live path
		self.assertEqual(self.webhook(live, path="/paystack/webhook/live", key=self.LIVE_KEY).status_code, 200)
		self.assertEqual(self.webhook(self.charge("BET-T-1", sub="ACCT_beta"), path="/paystack/webhook/test", key=self.LIVE_KEY).status_code, 404)
		self.assertEqual(len(self.site.posts), 1)

	def test_paystacks_domain_must_match_the_path(self):
		event = self.charge("ALP-D-1")
		event["data"]["domain"] = "live"
		self.assertEqual(self.webhook(event).status_code, 404)
		self.assertEqual(self.site.posts, [])

	def test_a_test_event_never_reaches_a_live_tenant_nor_the_reverse(self):
		self.go_live("beta")
		r = self.webhook(self.charge("BET-X-1", sub="ACCT_beta"))  # a test event, beta is live now
		self.assertEqual(r.status_code, 200)  # kept, reported
		self.assertEqual(self.site.posts, [])
		self.assertIn("environment mismatch", self.h.ledger.unrouted()[0]["reason"])
		r = self.webhook(self.charge("ALP-X-2"), path="/paystack/webhook/live", key=self.LIVE_KEY)  # alpha is on test
		self.assertEqual(self.site.posts, [])
		self.assertEqual(self.h.ledger.unrouted()[0]["environment"], "live")

	def test_the_forward_is_signed_with_its_environment(self):
		self.webhook(self.charge("ALP-F-1"))
		url, raw, headers = self.site.posts[0]
		self.assertEqual(headers["X-Estavo-Environment"], "test")
		_, as_test = hooks_app.sign_for_site("alpha-token-123", raw, int(headers["X-Estavo-Timestamp"]), env="test")
		_, as_live = hooks_app.sign_for_site("alpha-token-123", raw, int(headers["X-Estavo-Timestamp"]), env="live")
		self.assertEqual(headers["X-Estavo-Signature"], as_test)
		self.assertNotEqual(as_test, as_live)

	def test_the_sites_account_must_be_on_the_tenants_environment(self):
		body = {"reference": "ALP-E-1", "amount_kobo": 1000, "email": "a@example.com"}
		r = self.api("post", "/v1/initialize", body=body, account_env="live")
		self.assertEqual(r.status_code, 409)
		self.assertIn("is on Paystack test, but the site's gateway account is live", r.get_json()["error"])
		r = self.api("post", "/v1/initialize", body=body, account_env=None)
		self.assertEqual(r.status_code, 400)
		self.go_live("alpha")
		self.h.ledger.set_subaccount("alpha", "ACCT_alpha_live", True, environment="live")
		r = self.api("post", "/v1/initialize", body=dict(body, reference="ALP-E-2"), account_env="sandbox")
		self.assertEqual(r.status_code, 409)
		r = self.api("post", "/v1/initialize", body=dict(body, reference="ALP-E-3"), account_env="live")
		self.assertEqual(r.status_code, 200, r.get_json())
		sent = [c for c in self.fake.calls if c[1] == "/transaction/initialize"][-1]
		self.assertEqual(sent[2]["subaccount"], "ACCT_alpha_live")
		self.assertEqual(sent[2]["metadata"]["estavo_environment"], "live")
		self.assertEqual(sent[3]["Authorization"], f"Bearer {self.LIVE_KEY}")  # the live client, with the live key

	def test_subaccounts_are_kept_per_environment(self):
		self.go_live("alpha")  # alpha's subaccount is a test one: on live it has none
		r = self.api("post", "/v1/initialize", body={"reference": "ALP-S-1", "amount_kobo": 1000, "email": "a@example.com"}, account_env="live")
		self.assertEqual((r.status_code, r.get_json()["error"]), (409, "this estate has no Paystack subaccount yet"))
		self.assertEqual(self.h.ledger.subaccount("alpha", "test")["code"], "ACCT_alpha")
		self.assertIsNone(self.h.ledger.subaccount("alpha", "live"))

	def test_a_live_tenant_without_a_live_key_is_refused(self):
		self.go_live("alpha", with_key=False)
		self.h.ledger.set_subaccount("alpha", "ACCT_alpha_live", True, environment="live")
		r = self.api("post", "/v1/initialize", body={"reference": "ALP-K-1", "amount_kobo": 1000, "email": "a@example.com"}, account_env="live")
		self.assertEqual(r.status_code, 503)
		self.assertIn("no Paystack live key", r.get_json()["error"])

	def test_verify_refuses_a_transaction_of_the_other_environment(self):
		self.fake.verify["ALP-V-1"] = {"status": "success", "reference": "ALP-V-1", "amount": 1000, "domain": "live"}
		r = self.api("get", "/v1/verify/ALP-V-1")
		self.assertEqual(r.status_code, 409)
		self.assertIsNone(self.h.ledger.share("ALP-V-1"))

	def test_ledger_rows_carry_their_environment(self):
		self.go_live("alpha")
		self.h.ledger.set_subaccount("alpha", "ACCT_alpha_live", True, environment="live")
		self.webhook(self.charge("ALP-G-1", sub="ACCT_alpha_live"), path="/paystack/webhook/live", key=self.LIVE_KEY)
		self.assertEqual(self.h.ledger.share("ALP-G-1")["environment"], "live")
		self.assertEqual(self.h.ledger.query("select environment from events where reference = 'ALP-G-1'")[0]["environment"], "live")
		self.assertEqual(self.h.ledger.totals("alpha", environment="test")["n"], 0)
		self.assertEqual(self.h.ledger.totals("alpha", environment="live")["n"], 1)

	def test_a_self_test_on_a_live_tenant_uses_the_live_path_and_key(self):
		self.go_live("alpha")
		r = self.api("post", "/v1/selftest", body={"account_environment": "live", "send_webhook": False})
		out = r.get_json()
		self.assertEqual(out["webhook_url"], "https://hooks.flexsourceltd.com/paystack/webhook/live")
		self.assertTrue(out["ok"], out)


class TestPayWithTransfer(HooksBase):
	"""Spec 6, phase 3c: /v1/transfer opens a one-time account through Paystack's Charge API, on the same rules as a checkout."""

	def write_gamma(self):
		text = tenant_yaml("gamma", "GAM", "Gamma Estate", "gamma.example.com") + "  environment: test\n  allow_no_subaccount: true\n"
		(self.tmp / "tenants/gamma.yaml").write_text(text)
		(self.tmp / "secrets/sites/gamma.example.com.token").write_text("gamma-token-789")
		self.licence("gamma", "gamma.example.com", expiry="2027-12-31")
		self.h._loaded = 0

	def transfer(self, site="alpha.example.com", token="alpha-token-123", **over):
		body = {"reference": "ALP-U1-30", "amount_kobo": 250000, "email": "a@example.com", "expires_at": "2026-12-20T10:00:00Z",
		        "account_environment": "sandbox", "metadata": {"unit": "U1"}}
		body.update(over)
		return self.api("post", "/v1/transfer", site, token, body, account_env=None)

	def charge_call(self):
		return [c for c in self.fake.calls if c[1] == "/charge"][-1]

	def test_it_answers_with_the_one_time_account_and_charges_with_the_split(self):
		r = self.transfer()
		self.assertEqual(r.status_code, 200, r.get_json())
		out = r.get_json()
		self.assertEqual((out["account_number"], out["bank"], out["account_name"], out["status"]),
		                 ("1260482864", "Test Bank", "PAYSTACK CHECKOUT", "pending_bank_transfer"))
		self.assertEqual(out["expires_at"], "2026-12-20T10:00:00Z")
		sent = self.charge_call()[2]
		self.assertEqual((sent["subaccount"], sent["transaction_charge"], sent["bearer"], sent["reference"]), ("ACCT_alpha", 0, "subaccount", "ALP-U1-30"))  # company-paid: a 0 split
		self.assertEqual(sent["bank_transfer"], {"account_expires_at": "2026-12-20T10:00:00Z"})
		self.assertEqual(sent["metadata"]["tenant"], "alpha")
		self.assertEqual(self.charge_call()[3]["Authorization"], f"Bearer {KEY}")

	def test_the_same_refusals_as_a_checkout(self):
		for body, status in (({"reference": "BET-U1-1"}, 403), ({"amount_kobo": 0}, 400), ({"account_environment": "live"}, 409),
		                     ({"account_environment": None}, 400)):
			with self.subTest(body=body):
				r = self.transfer(**body)
				self.assertEqual(r.status_code, status, (body, r.get_json()))
		self.assertEqual([c for c in self.fake.calls if c[1] == "/charge"], [])
		self.assertEqual(self.transfer(flexsource_fee_kobo=100).status_code, 400)  # a site never names Flexsource's share

	def test_an_unrequested_expiry_is_left_to_paystack(self):
		self.transfer(expires_at="")
		self.assertEqual(self.charge_call()[2]["bank_transfer"], {})

	def test_a_charge_that_gives_no_account_is_refused_with_its_reason(self):
		self.fake.charge_refused = "Bank transfer is not available"
		r = self.transfer()
		self.assertEqual(r.status_code, 502)
		self.assertIn("Bank transfer is not available", r.get_json()["error"])

	def test_without_a_subaccount_while_kyc_is_pending_the_split_is_skipped(self):
		self.write_gamma()
		r = self.api("post", "/v1/transfer", "gamma.example.com", "gamma-token-789", account_env=None,
		             body={"reference": "GAM-0002", "amount_kobo": 1010900, "email": "a@example.com", "account_environment": "sandbox"})
		self.assertEqual(r.status_code, 200, r.get_json())
		sent = self.charge_call()[2]
		self.assertNotIn("subaccount", sent)
		self.assertNotIn("transaction_charge", sent)
		self.assertNotIn("bearer", sent)
		self.assertEqual(sent["metadata"]["estavo_split"], "skipped")
		self.assertEqual(r.get_json()["split_note"], "split skipped (no subaccount, test)")

	def test_a_live_estate_charges_with_the_live_key_and_its_live_subaccount(self):
		self.go_live("alpha")
		self.h.ledger.set_subaccount("alpha", "ACCT_alpha_live", True, environment="live")
		r = self.transfer(account_environment="live")
		self.assertEqual(r.status_code, 200, r.get_json())
		sent = self.charge_call()
		self.assertEqual((sent[2]["subaccount"], sent[3]["Authorization"]), ("ACCT_alpha_live", f"Bearer {self.LIVE_KEY}"))
		self.assertEqual(sent[2]["metadata"]["estavo_environment"], "live")


class TestPaymentSafeguards(HooksBase):
	"""Spec 9.5 (phase 3e): the bank account is resolved first, the split has a status, every change is kept, a mismatch raises an
	alert, and the no-split exception fails closed."""

	def cli(self, *argv, by="gabriel"):
		from estavo_hooks import cli
		return cli.run(self.h, list(argv), by=by)

	def fail(self, *argv):
		with self.assertRaises(SystemExit) as cm:
			self.cli(*argv)
		return str(cm.exception)

	CREATE = ("subaccount-create", "gamma", "--business-name", "Gamma Estate", "--bank-code", "058", "--account-number", "0123456789")

	def write_gamma(self, extra="  environment: test\n", staging=True):
		text = tenant_yaml("gamma", "GAM", "Gamma Estate", "gamma.example.com").replace("staging: true", f"staging: {str(staging).lower()}")
		(self.tmp / "tenants/gamma.yaml").write_text(text + extra)
		(self.tmp / "secrets/sites/gamma.example.com.token").write_text("gamma-token-789")
		self.licence("gamma", "gamma.example.com", expiry="2027-12-31")
		self.h._loaded = 0

	# -- the bank account is resolved before a subaccount exists --------------------------------------------------------
	def test_create_first_asks_the_bank_and_creates_nothing(self):
		self.write_gamma()
		out = self.cli(*self.CREATE)
		self.assertEqual((out["created"], out["resolved_account_name"]), (False, "ALPHA ESTATE RESIDENTS ASSOCIATION"))
		self.assertIn("--confirm-name", out["next"])
		self.assertEqual([c for c in self.fake.calls if c[1] == "/subaccount"], [])
		self.assertIsNone(self.h.ledger.subaccount("gamma", "test"))

	def test_create_needs_the_name_the_bank_gave(self):
		self.write_gamma()
		self.assertIn("does not match", self.fail(*self.CREATE, "--confirm-name", "Someone Else Ltd"))
		self.assertIsNone(self.h.ledger.subaccount("gamma", "test"))
		out = self.cli(*self.CREATE, "--confirm-name", "alpha  estate residents association")  # case and spacing do not matter
		self.assertEqual((out["created"], out["subaccount"], out["account"]), (True, "ACCT_new1", "******6789"))
		row = self.h.ledger.subaccount("gamma", "test")
		self.assertEqual((row["code"], row["status"], row["bank_code"], row["account_name"], row["by"]),
		                 ("ACCT_new1", "active", "058", "ALPHA ESTATE RESIDENTS ASSOCIATION", "gabriel"))

	def test_an_account_the_bank_cannot_resolve_is_refused(self):
		self.write_gamma()
		self.fake.resolve_fails = True
		self.assertIn("could not be verified", self.fail(*self.CREATE, "--confirm-name", "X"))
		self.assertEqual([c for c in self.fake.calls if c[1] == "/subaccount"], [])

	# -- split status ----------------------------------------------------------------------------------------------
	def test_a_disabled_split_stops_every_collection_and_never_falls_back_to_no_split(self):
		self.write_gamma(extra="  environment: test\n  allow_no_subaccount: true\n")
		self.assertEqual(self.api("get", "/v1/status", "gamma.example.com", "gamma-token-789").get_json()["split_status"], "not_configured")
		self.h.ledger.set_subaccount("gamma", "ACCT_g", True, "gabriel", "test", reason="set")
		self.assertEqual(self.api("get", "/v1/status", "gamma.example.com", "gamma-token-789").get_json()["split_status"], "active")
		self.assertEqual(self.cli("subaccount-disable", "gamma", "--reason", "bank details under review")["split_status"], "disabled")
		for path, body in (("/v1/initialize", {}), ("/v1/transfer", {"expires_at": ""})):
			r = self.api("post", path, "gamma.example.com", "gamma-token-789", account_env="sandbox",
			             body={"reference": "GAM-0009", "amount_kobo": 1000, "email": "a@example.com", **body})
			self.assertEqual((r.status_code, r.get_json()["error"]), (409, "this estate's payment split is disabled"), path)
		self.assertEqual([c for c in self.fake.calls if c[1] in ("/transaction/initialize", "/charge")], [])
		self.assertFalse(self.h.no_subaccount_allowed(self.h.tenants()["GAM"]))  # even with the KYC flag set
		self.assertEqual(self.cli("subaccount-enable", "gamma", "--reason", "confirmed")["split_status"], "active")
		r = self.api("post", "/v1/initialize", "gamma.example.com", "gamma-token-789", account_env="sandbox",
		             body={"reference": "GAM-0010", "amount_kobo": 1000, "email": "a@example.com"})
		self.assertEqual(r.status_code, 200)

	def test_a_reason_is_required_for_every_change(self):
		self.write_gamma()
		self.h.ledger.set_subaccount("gamma", "ACCT_g", True, "gabriel", "test")
		for argv in (("subaccount-disable", "gamma"), ("subaccount-disable", "gamma", "--reason", " "), ("subaccount-set", "gamma", "--code", "ACCT_h")):
			with self.subTest(argv=argv):
				self.assertIn("reason is required", self.fail(*argv))

	def test_every_change_is_kept_with_who_when_and_why(self):
		self.write_gamma()
		self.cli(*self.CREATE, "--confirm-name", "ALPHA ESTATE RESIDENTS ASSOCIATION", by="gabriel")
		self.cli("subaccount-disable", "gamma", "--reason", "under review", by="ops-1")
		self.cli("subaccount-enable", "gamma", "--reason", "cleared", by="gabriel")
		self.cli("subaccount-set", "gamma", "--code", "ACCT_other", "--verified", "--reason", "replaced by the estate", by="gabriel")
		history = self.cli("history", "gamma")
		self.assertEqual([(r["by"], r["status"], r["subaccount"], r["verified"], r["reason"]) for r in history], [
			("gabriel", "active", "ACCT_new1", False, "created; the bank confirmed the account name: ALPHA ESTATE RESIDENTS ASSOCIATION"),
			("ops-1", "disabled", "ACCT_new1", False, "under review"), ("gabriel", "active", "ACCT_new1", False, "cleared"),
			("gabriel", "active", "ACCT_other", True, "replaced by the estate")])
		self.assertTrue(all(r["at"] for r in history))
		self.assertEqual(history[0]["account"], "******6789")  # never the full number
		with self.assertRaises(Exception):  # append-only: the history cannot be edited
			self.h.ledger._write("update subaccounts set reason = 'x'")

	# -- the alert -------------------------------------------------------------------------------------------------
	def test_a_payment_with_another_estates_subaccount_raises_an_alert_the_master_can_acknowledge(self):
		self.webhook(self.charge("ALP-M-1", sub="ACCT_beta"))  # alpha's reference, beta's subaccount
		alerts = self.cli("alerts")
		self.assertEqual(len(alerts), 1)
		self.assertEqual((alerts[0]["kind"], alerts[0]["tenant"], alerts[0]["reference"], alerts[0]["environment"]), ("payment mismatch", "alpha", "ALP-M-1", "test"))
		self.assertIn("subaccount does not match", alerts[0]["detail"])
		self.assertEqual(self.site.posts, [])
		self.assertIn("note is required", self.fail("alerts", "--ack", str(alerts[0]["id"])))
		self.assertEqual(self.cli("alerts", "--ack", str(alerts[0]["id"]), "--note", "checked: a test payment"), [])
		self.assertEqual(self.cli("status")["alerts"], 0)

	def test_a_test_event_for_a_live_tenant_raises_an_alert(self):
		self.go_live("beta")
		self.webhook(self.charge("BET-X-3", sub="ACCT_beta"))
		self.assertIn("environment mismatch", self.cli("alerts")[0]["detail"])

	def test_an_ordinary_unknown_prefix_is_not_an_alert(self):
		self.webhook(self.charge("ZZQ-1"))
		self.assertEqual(self.cli("alerts"), [])

	def test_verify_of_a_transaction_on_another_subaccount_raises_an_alert(self):
		self.fake.verify["ALP-V-9"] = {"status": "success", "reference": "ALP-V-9", "amount": 1000, "subaccount": {"subaccount_code": "ACCT_beta"}}
		r = self.api("get", "/v1/verify/ALP-V-9")
		self.assertEqual(r.status_code, 409)
		self.assertEqual(self.cli("alerts")[0]["tenant"], "alpha")

	# -- the no-split exception fails closed ----------------------------------------------------------------------
	def no_split(self, **kw):
		self.write_gamma(**kw)
		return self.h.no_subaccount_allowed(self.h.tenants()["GAM"])

	def test_the_no_split_exception_is_open_only_when_everything_holds(self):
		self.assertTrue(self.no_split(extra="  environment: test\n  allow_no_subaccount: true\n"))

	def test_every_other_case_is_closed(self):
		on = "  allow_no_subaccount: true\n"
		cases = {
			"no flag": dict(extra="  environment: test\n"),
			"flag is the text 'true'": dict(extra="  environment: test\n  allow_no_subaccount: 'true'\n"),
			"flag is 1": dict(extra="  environment: test\n  allow_no_subaccount: 1\n"),
			"not staging": dict(extra="  environment: test\n" + on, staging=False),
			"environment live": dict(extra="  environment: live\n" + on),
			"environment missing and a live key": dict(extra=on),
		}
		(self.tmp / "secrets/paystack-live.env").write_text(f"PAYSTACK_SECRET_KEY={self.LIVE_KEY}")
		for name, kw in cases.items():
			with self.subTest(name):
				if name == "environment missing and a live key":
					(self.tmp / "secrets/paystack-test.env").write_text(f"PAYSTACK_SECRET_KEY={self.LIVE_KEY}")  # the test file holds a live key
				self.assertFalse(self.no_split(**kw), name)
		(self.tmp / "secrets/paystack-test.env").write_text(f"PAYSTACK_SECRET_KEY={KEY}")

	def test_a_missing_staging_key_in_the_registry_is_closed(self):
		self.write_gamma(extra="  environment: test\n  allow_no_subaccount: true\n")
		text = (self.tmp / "tenants/gamma.yaml").read_text().replace("staging: true\n", "")
		(self.tmp / "tenants/gamma.yaml").write_text(text)
		self.h._loaded = 0
		self.assertFalse(self.h.no_subaccount_allowed(self.h.tenants()["GAM"]))

	def test_no_test_key_installed_is_closed(self):
		self.write_gamma(extra="  environment: test\n  allow_no_subaccount: true\n")
		(self.tmp / "secrets/paystack-test.env").unlink()
		self.assertFalse(self.h.no_subaccount_allowed(self.h.tenants()["GAM"]))
		(self.tmp / "secrets/paystack-test.env").write_text(f"PAYSTACK_SECRET_KEY={KEY}")


class TestLicenceCredit(HooksBase):
	"""Licence wallet spec sections 3 and 8: an append-only ledger per client and environment, posted once per reference."""

	TERMS = {**core.default_terms("flow"), "licensed_units": 20, "unit_price": 1000, "onboarding_fee": 50000}

	def flow_licence(self, tid="alpha", site="alpha.example.com"):
		self.licence(tid, site, None, issued="2027-02-01T00:00:00Z", plan="flow", terms=self.TERMS)

	def cli(self, *argv, by="gabriel"):
		from estavo_hooks import cli
		return cli.run(self.h, list(argv), by=by)

	def fail(self, *argv):
		with self.assertRaises(SystemExit) as cm:
			self.cli(*argv)
		return str(cm.exception)

	def post(self, kind="credit", category="topup", naira=1000, **kw):
		from estavo_hooks import wallet
		return wallet.post(self.h.ledger, "alpha", "test", kind, category, naira, **kw)

	def test_the_balance_is_credits_minus_debits_in_whole_kobo(self):
		self.post(naira=70000, reference="t1")
		self.post("debit", "subscription", 20000, reference="2027-02")
		self.post("credit", "sweep", 300.55, reference="ALP-1")
		self.assertEqual(self.h.ledger.wallet_balance("alpha", "test"), 5_030_055)
		self.post("debit", "whatsapp", 80000, reference="2027-02")
		self.assertEqual(self.h.ledger.wallet_balance("alpha", "test"), -2_969_945)  # it may go negative: that starts grace

	def test_an_entry_with_a_reference_is_posted_once(self):
		first, created = self.post("debit", "subscription", 20000, reference="2027-02")
		again, created_again = self.post("debit", "subscription", 20000, reference="2027-02")
		self.assertEqual((created, created_again, first["id"] == again["id"]), (True, False, True))
		self.assertEqual(self.h.ledger.wallet_balance("alpha", "test"), -2_000_000)
		self.post("debit", "subscription", 20000, reference="2027-03")  # another month is another entry
		self.assertEqual(self.h.ledger.wallet_balance("alpha", "test"), -4_000_000)
		self.post(reference="")
		self.post(reference="")  # without a reference nothing is merged (a hand entry)
		self.assertEqual(len(self.h.ledger.wallet_entries("alpha", "test")), 4)

	def test_clients_and_environments_never_mix(self):
		from estavo_hooks import wallet
		wallet.post(self.h.ledger, "alpha", "test", "credit", "topup", 100, reference="r")
		wallet.post(self.h.ledger, "alpha", "live", "credit", "topup", 200, reference="r")
		wallet.post(self.h.ledger, "beta", "test", "credit", "topup", 300, reference="r")
		self.assertEqual([self.h.ledger.wallet_balance(c, e) for c, e in (("alpha", "test"), ("alpha", "live"), ("beta", "test"), ("beta", "live"))],
		                 [10000, 20000, 30000, 0])

	def test_only_the_right_kind_of_entry_is_accepted(self):
		from estavo_hooks import wallet
		for args in (("credit", "subscription", 5), ("debit", "topup", 5), ("credit", "topup", 0), ("credit", "topup", -5), ("loan", "topup", 5),
		             ("credit", "adjustment", 5)):
			with self.subTest(args=args), self.assertRaises(wallet.WalletError):
				wallet.post(self.h.ledger, "alpha", "test", *args, reason="")
		self.assertEqual(self.h.ledger.wallet_entries("alpha", "test"), [])

	def test_entries_cannot_be_changed_or_removed(self):
		self.post(reference="x")
		for sql in ("update wallet_entries set amount = 1", "delete from wallet_entries"):
			with self.subTest(sql=sql), self.assertRaises(Exception):
				self.h.ledger._write(sql)

	def test_a_hand_entry_names_the_host_user_passed_by_ops(self):
		self.flow_licence()
		out = self.cli("wallet-credit", "alpha", "--category", "adjustment", "--amount", "10", "--reason", "check", "--by", "ops-user")
		self.assertEqual(out["entry"]["by"], "ops-user")

	def test_the_master_enters_credits_and_adjustments_with_a_reason(self):
		self.flow_licence()
		out = self.cli("wallet-credit", "alpha", "--category", "topup", "--amount", "70000", "--reference", "GTB-20261223-77", "--reason", "bank transfer received")
		self.assertEqual((out["created"], out["balance"], out["entry"]["by"]), (True, 70000.0, "gabriel"))
		self.assertFalse(self.cli("wallet-credit", "alpha", "--category", "topup", "--amount", "70000", "--reference", "GTB-20261223-77", "--reason", "again")["created"])
		self.assertEqual(self.h.ledger.wallet_balance("alpha", "test"), 7_000_000)  # a transfer recorded twice counts once
		out = self.cli("wallet-debit", "alpha", "--category", "adjustment", "--amount", "500", "--reason", "goodwill credit reversed")
		self.assertEqual(out["balance"], 69500.0)

	def test_by_hand_only_what_a_person_may_do(self):
		for argv in (("wallet-debit", "alpha", "--category", "subscription", "--amount", "5", "--reason", "x"),
		             ("wallet-credit", "alpha", "--category", "sweep", "--amount", "5", "--reason", "x")):
			self.assertIn("may only be one of", self.fail(*argv))
		for argv in (("wallet-credit", "alpha", "--category", "topup", "--amount", "5"), ("wallet-credit", "alpha", "--category", "topup", "--amount", "5", "--reason", " ")):
			self.assertIn("reason is required", self.fail(*argv))
		self.assertIn("above zero", self.fail("wallet-credit", "alpha", "--category", "topup", "--amount", "0", "--reason", "none"))
		self.assertEqual(self.h.ledger.wallet_entries("alpha", "test"), [])

	def test_a_flow_licence_activates_when_the_required_prepayment_has_arrived(self):
		self.flow_licence()
		summary = self.cli("wallet", "alpha")
		self.assertEqual((summary["plan"], summary["required_prepayment"], summary["activated"]), ("flow", 90000.0, False))  # 50,000 + 2 x 20,000
		self.cli("wallet-credit", "alpha", "--category", "onboarding_prepayment", "--amount", "89999", "--reason", "part payment")
		self.assertFalse(self.cli("wallet", "alpha")["activated"])
		self.cli("wallet-credit", "alpha", "--category", "onboarding_prepayment", "--amount", "1", "--reason", "the rest")
		after = self.cli("wallet", "alpha")
		self.assertEqual((after["activated"], after["prepaid"], after["balance"]), (True, 90000.0, 90000.0))
		self.assertEqual((after["expected_monthly_charge"], after["target_balance"]), (20000.0, 20000.0))

	def test_other_plans_and_old_licences_are_not_held_back(self):
		self.licence("alpha", "alpha.example.com", "2027-12-31")  # a licence from before plans
		summary = self.cli("wallet", "alpha")
		self.assertEqual((summary["plan"], summary["activated"], summary["required_prepayment"], summary["expected_monthly_charge"]), (None, True, 0.0, 0.0))

	def test_the_site_reads_it_through_the_internal_api_in_naira(self):
		self.flow_licence()
		self.cli("wallet-credit", "alpha", "--category", "topup", "--amount", "1234.56", "--reference", "r1", "--reason", "transfer")
		r = self.api("get", "/v1/wallet")
		self.assertEqual(r.status_code, 200)
		body = r.get_json()
		self.assertEqual((body["balance"], body["environment"], body["entries"][0]["amount"], body["entries"][0]["category"]), (1234.56, "test", 1234.56, "topup"))
		self.assertEqual(self.api("get", "/v1/wallet", "beta.example.com", "beta-token-456").get_json()["balance"], 0.0)  # its own client only
		self.assertEqual(self.api("get", "/v1/wallet", token="wrong").status_code, 401)

	def test_the_test_and_live_credit_are_kept_apart_for_a_client(self):
		self.flow_licence()
		self.cli("wallet-credit", "alpha", "--category", "topup", "--amount", "100", "--reason", "test money")
		self.go_live("alpha")
		self.assertEqual(self.cli("wallet", "alpha")["balance"], 0.0)  # on live the credit is its own, empty



class TestSweep(HooksBase):
	"""Licence wallet spec section 5: Flexsource's capped share of an online payment, taken by a per-payment split group, credited only
	when Paystack confirms the payment, and never from a client that is not on the Flow plan."""

	TERMS = {**core.default_terms("flow"), "licensed_units": 20, "unit_price": 1000, "onboarding_fee": 0}  # target 20,000; cap 3%

	def setUp(self):
		super().setUp()
		self.licence("alpha", "alpha.example.com", None, issued="2027-02-01T00:00:00Z", plan="flow", terms=self.TERMS)

	def start(self, ref="ALP-U1-40", amount=1_000_000, path="/v1/initialize", **extra):
		body = {"reference": ref, "amount_kobo": amount, "email": "a@example.com", "account_environment": "sandbox"}
		if path == "/v1/transfer":
			body["expires_at"] = "2026-12-24T10:00:00Z"
		return self.api("post", path, account_env=None, body={**body, **extra})

	def group_call(self):
		return [c for c in self.fake.calls if c[1] == "/split" and c[0] == "POST"]

	def sent(self, path="/transaction/initialize"):
		return [c for c in self.fake.calls if c[1] == path][-1][2]

	def paid(self, ref, group_code="SPL_test1", integration=29_250, amount=1_000_000, event="charge.success"):
		data = {"id": 5, "status": "success" if event == "charge.success" else "failed", "reference": ref, "amount": amount, "currency": "NGN", "fees": 25_000,
		        "split": {"split_code": group_code, "shares": {"paystack": 25_000, "integration": integration,
		                                                       "subaccounts": [{"amount": 945_750, "subaccount_code": "ACCT_alpha"}]}}}
		return self.webhook({"event": event, "data": data})

	def balance(self):
		return self.h.ledger.wallet_balance("alpha", "test")

	def test_a_payment_carries_a_split_group_with_exactly_the_sweep_share(self):
		r = self.start()
		self.assertEqual(r.status_code, 200, r.get_json())
		self.assertEqual(r.get_json()["sweep_kobo"], 30_000)  # 3% of 10,000, the target (20,000) is far off
		made = self.group_call()
		self.assertEqual(len(made), 1)
		body = made[0][2]
		self.assertEqual((body["type"], body["bearer_type"], body["currency"]), ("flat", "all-proportional", "NGN"))
		self.assertEqual(body["subaccounts"], [{"subaccount": "ACCT_alpha", "share": 970_000}])  # the client's; the 30,000 left is Flexsource's
		request = self.sent()
		self.assertEqual(request["split_code"], "SPL_test1")
		for gone in ("subaccount", "transaction_charge", "bearer"):
			self.assertNotIn(gone, request)
		self.assertEqual(request["metadata"]["estavo_sweep_kobo"], 30_000)
		row = self.h.ledger.sweep("ALP-U1-40")
		self.assertEqual((row["amount"], row["payment"], row["split_code"], row["state"]), (30_000, 1_000_000, "SPL_test1", None))
		self.assertEqual(self.balance(), 0)  # nothing is credited until Paystack confirms

	def test_a_transfer_takes_the_same_group(self):
		r = self.start("ALP-U1-41", path="/v1/transfer")
		self.assertEqual((r.status_code, r.get_json()["sweep_kobo"]), (200, 30_000))
		self.assertEqual(self.sent("/charge")["split_code"], "SPL_test1")
		self.assertNotIn("subaccount", self.sent("/charge"))

	def test_the_main_account_never_gets_more_than_the_share(self):
		for n, amount in enumerate((100, 777, 12_345, 1_000_000, 987_654_321), 1):
			with self.subTest(amount=amount):
				self.fake.calls.clear()
				r = self.start(f"ALP-U1-5{n}", amount=amount)
				share = r.get_json()["sweep_kobo"]
				if share:
					group = self.group_call()[-1][2]["subaccounts"][0]["share"]
					self.assertEqual(amount - group, share)  # what falls to the main account is the share and nothing else
				self.assertLessEqual(share, amount * 3 // 100)

	def test_success_credits_what_flexsource_received_once(self):
		self.start()
		self.paid("ALP-U1-40", integration=29_250)
		self.assertEqual(self.balance(), 29_250)  # net of its part of Paystack's fee
		self.paid("ALP-U1-40", integration=29_250)  # Paystack sends it again
		self.assertEqual(self.balance(), 29_250)
		self.assertEqual(self.h.ledger.sweep("ALP-U1-40")["state"], "confirmed")
		entries = self.h.ledger.wallet_entries("alpha", "test")
		self.assertEqual([(e["kind"], e["category"], e["reference"]) for e in entries], [("credit", "sweep", "ALP-U1-40")])
		self.assertTrue([c for c in self.fake.calls if c[0] == "PUT" and c[1].startswith("/split/")])  # the group is closed
		share = self.h.ledger.share("ALP-U1-40")
		self.assertEqual((share["flexsource_share"], share["estate_share"], share["paystack_fee"]), (29_250, 945_750, 25_000))
		self.assertEqual(self.site.posts[0][2]["X-Estavo-Environment"], "test")  # and it is forwarded to the site as before

	def test_a_failed_payment_cancels_it_and_credits_nothing(self):
		self.start()
		self.assertEqual(self.h.ledger.sweeps_pending_total("alpha", "test"), 30_000)
		self.paid("ALP-U1-40", event="charge.failed")
		self.assertEqual((self.balance(), self.h.ledger.sweep("ALP-U1-40")["state"], self.h.ledger.sweeps_pending_total("alpha", "test")), (0, "cancelled", 0))
		self.paid("ALP-U1-40")  # a late success after a cancel: the first outcome stands, no credit
		self.assertEqual(self.balance(), 0)

	def test_the_share_shrinks_near_the_target_and_counts_what_is_already_pending(self):
		self.h.ledger.add_wallet_entry("alpha", "test", "credit", "topup", 1_995_000, "t", "", "")  # 19,950 of 20,000
		self.assertEqual(self.start("ALP-U1-60").get_json()["sweep_kobo"], 5_000)  # only 50 is missing
		self.assertEqual(self.start("ALP-U1-61").get_json()["sweep_kobo"], 0)  # and it is already on its way
		self.assertEqual(len(self.group_call()), 1)
		self.assertNotIn("split_code", self.sent())  # the second goes the ordinary way
		self.assertEqual(self.sent()["subaccount"], "ACCT_alpha")

	def test_nothing_is_swept_at_the_target(self):
		self.h.ledger.add_wallet_entry("alpha", "test", "credit", "topup", 2_000_000, "t", "", "")
		r = self.start()
		self.assertEqual((r.get_json()["sweep_kobo"], self.group_call()), (0, []))

	def test_only_the_flow_plan_is_swept(self):
		self.licence("alpha", "alpha.example.com", "2027-12-31", issued="2027-03-01T00:00:00Z")  # a licence from before plans, now the newest
		self.assertEqual((self.start().get_json()["sweep_kobo"], self.group_call()), (0, []))
		flat = {**core.default_terms("flow"), "licensed_units": 20, "billing_basis": "flat", "flat_monthly_charge": 90_000, "sweep_cap_percent": 0}
		self.licence("alpha", "alpha.example.com", None, issued="2027-04-01T00:00:00Z", plan="flow", terms=flat)
		self.assertEqual((self.start("ALP-U1-70").get_json()["sweep_kobo"], self.group_call()), (0, []))

	def test_a_rent_payment_sweeps_a_percentage_of_the_rent_part_only(self):
		rent = {**core.default_terms("flow"), "licensed_units": 20, "billing_basis": "percent_of_rent", "rent_fee_percent": 4, "rent_fee_minimum_per_unit": 500}
		self.licence("alpha", "alpha.example.com", None, issued="2027-04-01T00:00:00Z", plan="flow", terms=rent)
		r = self.start(amount=15_000_000, rent_kobo=12_000_000)  # 150,000 paid, 120,000 of it rent
		self.assertEqual(r.get_json()["sweep_kobo"], 480_000)  # 4% of the rent: 4,800, nothing from the levies
		self.assertEqual(self.group_call()[0][2]["subaccounts"][0]["share"], 15_000_000 - 480_000)

	def test_if_paystack_refuses_the_group_the_payment_still_goes_ahead(self):
		self.fake.split_refused = "Split name already exists"
		r = self.start()
		self.assertEqual((r.status_code, r.get_json()["sweep_kobo"]), (200, 0))
		request = self.sent()
		self.assertEqual((request["subaccount"], request["bearer"]), ("ACCT_alpha", "subaccount"))  # the ordinary path
		self.assertIsNone(self.h.ledger.sweep("ALP-U1-40"))
		alert = self.h.ledger.open_alerts()[0]
		self.assertEqual((alert["kind"], alert["reference"]), ("sweep skipped", "ALP-U1-40"))

	def test_no_sweep_without_a_subaccount_and_no_site_can_ask_for_one(self):
		self.fake.calls.clear()
		r = self.start(flexsource_fee_kobo=5000)
		self.assertEqual(r.status_code, 400)  # a site never names Flexsource's share
		self.assertEqual(self.group_call(), [])

	def test_an_event_for_another_group_is_not_credited(self):
		self.start()
		self.paid("ALP-U1-40", group_code="SPL_somebody_elses")
		self.assertEqual((self.balance(), self.h.ledger.sweep("ALP-U1-40")["state"]), (0, None))
		self.assertEqual(self.h.ledger.open_alerts()[0]["kind"], "payment mismatch")

	def test_a_group_naming_another_clients_subaccount_is_refused_like_any_mismatch(self):
		self.start()
		data = {"id": 5, "status": "success", "reference": "ALP-U1-40", "amount": 1_000_000, "currency": "NGN", "fees": 25_000,
		        "split": {"split_code": "SPL_test1", "shares": {"paystack": 25_000, "integration": 29_250, "subaccounts": [{"amount": 945_750, "subaccount_code": "ACCT_beta"}]}}}
		self.webhook({"event": "charge.success", "data": data})
		self.assertEqual((self.balance(), self.site.posts), (0, []))
		self.assertEqual(self.h.ledger.open_alerts()[0]["kind"], "payment mismatch")

	def test_a_payment_whose_webhook_was_missed_is_found_by_the_sweeper(self):
		import time
		self.start()
		self.assertEqual(self.h.cancel_stale_sweeps(), 0)  # too young
		self.h.ledger._write("insert into sweeps (reference, client, environment, amount, payment, split_code, split_id, created_at) values (?,?,?,?,?,?,?,?)",
		                     ("ALP-OLD-1", "alpha", "test", 30_000, 1_000_000, "SPL_old", "9", time.time() - 4 * 3600))
		self.h.ledger._write("insert into sweeps (reference, client, environment, amount, payment, split_code, split_id, created_at) values (?,?,?,?,?,?,?,?)",
		                     ("ALP-OLD-2", "alpha", "test", 30_000, 1_000_000, "SPL_old2", "10", time.time() - 4 * 3600))
		self.fake.verify["ALP-OLD-1"] = {"status": "success", "reference": "ALP-OLD-1", "amount": 1_000_000, "currency": "NGN", "fees": 25_000,
		                                 "split": {"split_code": "SPL_old", "shares": {"paystack": 25_000, "integration": 29_250, "subaccounts": [{"amount": 945_750, "subaccount_code": "ACCT_alpha"}]}}}
		self.assertEqual(self.h.cancel_stale_sweeps(), 2)
		self.assertEqual((self.h.ledger.sweep("ALP-OLD-1")["state"], self.h.ledger.sweep("ALP-OLD-2")["state"]), ("confirmed", "cancelled"))
		self.assertEqual(self.balance(), 29_250)  # the paid one is credited, the abandoned one is not
		self.assertEqual(self.h.cancel_stale_sweeps(), 0)

	def test_test_and_live_are_swept_separately(self):
		self.go_live("alpha")
		self.h.ledger.set_subaccount("alpha", "ACCT_alpha_live", True, environment="live")
		self.licence("alpha", "alpha.example.com", None, issued="2027-05-01T00:00:00Z", plan="flow", terms=self.TERMS)
		r = self.api("post", "/v1/initialize", account_env="live", body={"reference": "ALP-U1-80", "amount_kobo": 1_000_000, "email": "a@example.com"})
		self.assertEqual((r.status_code, r.get_json()["sweep_kobo"]), (200, 30_000), r.get_json())
		self.assertEqual(self.group_call()[0][2]["subaccounts"][0]["subaccount"], "ACCT_alpha_live")
		self.assertEqual(self.h.ledger.sweep("ALP-U1-80")["environment"], "live")
		self.assertEqual(self.h.ledger.sweeps_pending_total("alpha", "test"), 0)


class TestUnitReports(HooksBase):
	"""The site's monthly unit counts (spec 2a) reach hooks, and feed the expected charge and the sweep target."""

	TERMS = {**core.default_terms("flow"), "licensed_units": 20, "unit_price": 1000, "onboarding_fee": 0}

	def setUp(self):
		super().setUp()
		self.licence("alpha", "alpha.example.com", None, issued="2027-02-01T00:00:00Z", plan="flow", terms=self.TERMS)

	def report(self, **kw):
		body = {"period": "2027-03", "count_on_first": 22, "peak": 24, "licensed_units": 20, "above_licence_months": 1}
		body.update(kw)
		return self.api("post", "/v1/units", body=body)

	def test_a_report_is_kept_and_the_latest_one_for_the_month_wins(self):
		self.assertEqual(self.report().get_json(), {"ok": True})
		self.report(peak=26)
		self.report(period="2027-02", count_on_first=19, peak=19)
		latest = self.h.ledger.unit_report("alpha", "test", "2027-03")
		self.assertEqual((latest["count_on_first"], latest["peak"], latest["above_months"]), (22, 26, 1))
		self.assertEqual(self.h.ledger.unit_report("alpha", "test")["period"], "2027-03")  # the newest month
		self.assertEqual(self.h.ledger.unit_report("beta", "test"), None)  # its own client only

	def test_impossible_reports_are_refused(self):
		for bad in ({"period": "March"}, {"period": "2027-13"}, {"peak": 10}, {"count_on_first": -1}, {"licensed_units": "many"}, {"peak": None}):
			with self.subTest(bad=bad):
				self.assertEqual(self.report(**bad).status_code, 400)
		self.assertIsNone(self.h.ledger.unit_report("alpha", "test"))
		self.assertEqual(self.api("post", "/v1/units", token="wrong", body={}).status_code, 401)

	def test_the_credit_view_uses_the_reported_count(self):
		before = self.api("get", "/v1/wallet").get_json()
		self.assertEqual((before["expected_monthly_charge"], before["units"]), (20000.0, None))  # the licensed floor
		self.report(peak=25)
		after = self.api("get", "/v1/wallet").get_json()
		self.assertEqual((after["expected_monthly_charge"], after["target_balance"], after["units"]["peak"]), (25000.0, 25000.0, 25))

	def test_the_sweep_target_follows_the_count(self):
		self.report(peak=30)  # target 30,000
		self.h.ledger.add_wallet_entry("alpha", "test", "credit", "topup", 2_999_000, "t", "", "")  # 29,990
		r = self.api("post", "/v1/initialize", account_env=None, body={"reference": "ALP-U1-90", "amount_kobo": 1_000_000, "email": "a@example.com",
		                                                              "account_environment": "sandbox"})
		self.assertEqual(r.get_json()["sweep_kobo"], 1000)  # only 10 is missing


class TestMonthlyJobs(HooksBase):
	"""Licence wallet spec section 4: the debit on the 1st at 00:30, the true-up, the 20th's request, the onboarding activation; every posting
	once per month however often the job runs."""

	TERMS = {**core.default_terms("flow"), "licensed_units": 20, "unit_price": 1000, "onboarding_fee": 50000}  # prepayment 90,000; month 20,000

	def at(self, y, m, d, hh=12, mm=0):
		import datetime as dt
		from estavo_hooks import jobs
		return dt.datetime(y, m, d, hh, mm, tzinfo=jobs.LAGOS)

	def entry(self, when, kind, category, naira, reference=""):
		"""A ledger entry made at a chosen time (the ledger cannot be edited, so the time is part of the insert)."""
		self.h.ledger._write("insert into wallet_entries (at, client, environment, kind, category, amount, reference, reason, by) values (?,?,?,?,?,?,?,?,?)",
		                     (when.timestamp(), "alpha", "test", kind, category, int(naira * 100), reference, "test", "test"))

	def go(self, now):
		from estavo_hooks import jobs
		out = {c: d for c, e, d in jobs.run_all(self.h, now)}
		return out.get("alpha")

	def balance(self):
		return self.h.ledger.wallet_balance("alpha", "test") / 100

	def lines(self, category=None):
		return sorted((e["category"], e["reference"], e["amount"] / 100) for e in self.h.ledger.wallet_entries("alpha", "test", 1000, category))

	def flow(self, **terms):
		self.licence("alpha", "alpha.example.com", None, issued="2027-02-01T00:00:00Z", plan="flow", terms={**self.TERMS, **terms})

	def report(self, period, first, peak, licensed=20):
		self.h.ledger.add_unit_report("alpha", "test", period, first, peak, licensed)

	def test_nothing_is_debited_before_the_prepayment_has_arrived(self):
		self.flow()
		self.entry(self.at(2027, 1, 5), "credit", "onboarding_prepayment", 89_999)
		self.go(self.at(2027, 3, 1, 0, 30))
		self.assertEqual(self.lines("subscription") + self.lines("onboarding_fee"), [])

	def test_activation_charges_the_onboarding_fee_once_and_the_subscription_starts_on_the_next_1st(self):
		self.flow()
		self.entry(self.at(2027, 1, 10), "credit", "onboarding_prepayment", 90_000)
		done = self.go(self.at(2027, 1, 20))
		self.assertEqual((done["onboarding_fee"], done["subscription"]), (50000.0, []))  # January is part of the onboarding
		self.assertEqual(self.balance(), 40_000.0)
		self.go(self.at(2027, 1, 21))
		self.assertEqual(self.lines("onboarding_fee"), [("onboarding_fee", "onboarding", 50000.0)])
		self.assertEqual(self.go(self.at(2027, 2, 1, 0, 29))["subscription"], [])  # 00:29: not yet
		self.assertEqual(self.go(self.at(2027, 2, 1, 0, 30))["subscription"], [("2027-02", 20000.0)])
		self.assertEqual(self.balance(), 20_000.0)

	def test_running_again_or_late_never_doubles_and_makes_up_missed_months(self):
		self.flow()
		self.entry(self.at(2027, 1, 10), "credit", "onboarding_prepayment", 90_000)
		self.go(self.at(2027, 2, 1, 1))
		self.go(self.at(2027, 2, 1, 1))
		self.go(self.at(2027, 2, 15))
		self.assertEqual(self.lines("subscription"), [("subscription", "2027-02", 20000.0)])
		done = self.go(self.at(2027, 5, 3))  # the service was down for three months
		self.assertEqual([p for p, _ in done["subscription"]], ["2027-03", "2027-04", "2027-05"])
		self.assertEqual(len(self.lines("subscription")), 4)
		self.assertEqual(self.balance(), 90_000 - 50_000 - 4 * 20_000)  # it goes negative: that starts grace on the site

	def test_the_month_is_debited_on_the_count_of_the_1st_with_the_licensed_floor(self):
		self.flow()
		self.entry(self.at(2027, 1, 10), "credit", "onboarding_prepayment", 90_000)
		self.report("2027-02", 22, 22)
		self.report("2027-03", 12, 12)
		self.go(self.at(2027, 3, 2))
		self.assertEqual(self.lines("subscription"), [("subscription", "2027-02", 22000.0), ("subscription", "2027-03", 20000.0)])

	def test_the_month_just_closed_is_trued_up_on_its_peak(self):
		self.flow()
		self.entry(self.at(2027, 1, 10), "credit", "onboarding_prepayment", 90_000)
		self.report("2027-02", 22, 25)
		self.go(self.at(2027, 2, 28, 23, 59))
		self.assertEqual(self.lines("true_up"), [])  # the month is not over yet
		done = self.go(self.at(2027, 3, 1, 0, 30))
		self.assertEqual(done["true_up"], [("2027-02", 3000.0)])  # 22 were debited on the 1st, the peak was 25
		self.go(self.at(2027, 3, 9))
		self.assertEqual(self.lines("true_up"), [("true_up", "2027-02", 3000.0)])

	def overage_case(self, plan, expiry, terms):
		self.licence("alpha", "alpha.example.com", expiry, issued="2027-02-01T00:00:00Z", plan=plan, terms={**terms, "licensed_units": 20, "overage_unit_price": 800})
		self.report("2027-02", 20, 23)
		done = self.go(self.at(2027, 3, 1, 0, 30))
		self.assertEqual((done["subscription"], done["onboarding_fee"], done["overage"]), ([], 0, [("2027-02", 2400.0)]))
		self.assertEqual(self.lines("overage"), [("overage", "2027-02", 2400.0)])
		self.assertEqual(self.lines("subscription") + self.lines("onboarding_fee"), [])  # no monthly charge and no activation step

	def test_annual_pays_only_overage(self):
		self.overage_case("annual", "2027-12-31", core.default_terms("annual"))

	def test_own_pays_only_overage(self):
		import datetime as dt
		self.overage_case("perpetual", None, core.default_terms("perpetual", dt.date(2027, 1, 1)))

	def test_a_flat_licence_is_debited_its_flat_amount_and_a_rental_business_no_monthly_charge(self):
		self.flow(billing_basis="flat", flat_monthly_charge=90_000, sweep_cap_percent=0, onboarding_fee=0, prepay_months_at_onboarding=1)
		self.entry(self.at(2027, 1, 10), "credit", "onboarding_prepayment", 90_000)
		self.assertEqual(self.go(self.at(2027, 2, 1, 1))["subscription"], [("2027-02", 90000.0)])

	def test_a_rental_business_pays_by_sweep_and_offline_debits_not_a_monthly_charge(self):
		self.flow(billing_basis="percent_of_rent", rent_fee_percent=4, rent_fee_minimum_per_unit=500, onboarding_fee=0)
		self.entry(self.at(2027, 1, 10), "credit", "onboarding_prepayment", 10_000)  # one month's expected fee, held as a deposit
		self.assertEqual(self.go(self.at(2027, 3, 5))["subscription"], [])
		self.assertEqual(self.balance(), 10_000.0)

	def test_the_20th_asks_for_the_gap_once_a_month(self):
		self.flow()
		self.entry(self.at(2027, 1, 10), "credit", "onboarding_prepayment", 90_000)
		self.entry(self.at(2027, 2, 2), "debit", "adjustment", 5_000, "adj-1")  # 90,000 - 50,000 fee - 20,000 February - 5,000 = 15,000  # the credit runs low
		self.assertIsNone(self.go(self.at(2027, 2, 19))["topup_request"])
		self.assertEqual(self.go(self.at(2027, 2, 20))["topup_request"], 5000.0)  # 15,000 held; next month needs 20,000
		self.assertIsNone(self.go(self.at(2027, 2, 21))["topup_request"])  # once per month
		self.assertEqual(self.h.ledger.topup_request("alpha", "test")["gap"], 500_000)
		self.entry(self.at(2027, 3, 3), "credit", "topup", 40_000, "GTB-1")
		self.assertIsNone(self.go(self.at(2027, 3, 21))["topup_request"])  # enough now: nothing to ask

	def test_the_request_is_shown_to_the_site_with_the_credit(self):
		self.flow()
		self.entry(self.at(2027, 1, 10), "credit", "onboarding_prepayment", 90_000)
		self.entry(self.at(2027, 2, 2), "debit", "adjustment", 5_000, "adj-1")  # 90,000 - 50,000 fee - 20,000 February - 5,000 = 15,000
		self.go(self.at(2027, 2, 20))
		body = self.api("get", "/v1/wallet").get_json()
		self.assertEqual(body["topup_request"], {"period": "2027-02", "gap": 5000.0})

	def test_a_licence_from_before_plans_and_a_client_without_a_licence_are_left_alone(self):
		self.licence("alpha", "alpha.example.com", "2027-12-31")
		self.assertEqual(self.go(self.at(2027, 3, 1, 1))["subscription"], [])
		self.assertEqual(self.lines(), [])

	def test_test_and_live_credits_are_debited_separately(self):
		self.flow()
		self.entry(self.at(2027, 1, 10), "credit", "onboarding_prepayment", 90_000)
		self.go_live("alpha")
		from estavo_hooks import jobs
		done = {(c, e): d for c, e, d in jobs.run_all(self.h, self.at(2027, 3, 2))}
		self.assertEqual(done[("alpha", "live")]["subscription"], [])  # the live credit is empty: not activated, nothing debited
		self.assertEqual(self.h.ledger.wallet_balance("alpha", "test"), 9_000_000)

	def test_the_master_can_run_the_jobs_by_hand(self):
		from estavo_hooks import cli
		self.flow()
		self.entry(self.at(2027, 1, 10), "credit", "onboarding_prepayment", 90_000)
		out = cli.run(self.h, ["run-jobs", "--at", "2027-02-01T09:00"], by="gabriel")
		self.assertEqual([(o["client"], o["done"]["subscription"]) for o in out if o["client"] == "alpha"], [("alpha", [("2027-02", 20000.0)])])

	def test_period_arithmetic(self):
		from estavo_hooks import jobs
		self.assertEqual((jobs.next_period("2027-12"), jobs.next_period("2027-03"), jobs.previous_period("2027-01"), jobs.previous_period("2027-03")),
		                 ("2028-01", "2027-04", "2026-12", "2027-02"))
		self.assertEqual(list(jobs.periods("2027-11", "2028-02")), ["2027-11", "2027-12", "2028-01", "2028-02"])


class TestNegativeSince(HooksBase):
	def at(self, d):
		import datetime as dt
		from estavo_hooks import jobs
		return dt.datetime(2027, 3, d, 12, tzinfo=jobs.LAGOS).timestamp()

	def entry(self, day, kind, naira):
		self.h.ledger._write("insert into wallet_entries (at, client, environment, kind, category, amount, reference, reason, by) values (?,?,?,?,?,?,?,?,?)",
		                     (self.at(day), "alpha", "test", kind, "topup" if kind == "credit" else "subscription", int(naira * 100), "", "t", "t"))

	def since(self):
		from estavo_hooks import wallet
		return wallet.negative_since(self.h.ledger, "alpha", "test")

	def test_the_day_the_credit_went_below_zero_and_stayed(self):
		self.assertIsNone(self.since())
		self.entry(1, "credit", 100)
		self.entry(3, "debit", 150)
		self.assertEqual(self.since(), "2027-03-03")
		self.entry(5, "debit", 10)  # deeper: the same run
		self.assertEqual(self.since(), "2027-03-03")

	def test_a_top_up_ends_it_and_a_later_dip_starts_a_new_one(self):
		self.entry(1, "credit", 100)
		self.entry(3, "debit", 150)
		self.entry(6, "credit", 200)
		self.assertIsNone(self.since())
		self.entry(9, "debit", 400)
		self.assertEqual(self.since(), "2027-03-09")

	def test_exactly_zero_is_not_negative(self):
		self.entry(1, "credit", 100)
		self.entry(2, "debit", 100)
		self.assertIsNone(self.since())

	def test_it_reaches_the_site_in_the_credit_view(self):
		self.entry(1, "credit", 100)
		self.entry(3, "debit", 150)
		self.assertEqual(self.api("get", "/v1/wallet").get_json()["negative_since"], "2027-03-03")


class TestTopUp(HooksBase):
	"""Licence wallet spec section 8 (Gabriel, 23 Dec): a client tops up its prepaid subscription credit by card; it bears Paystack's fee on top
	unless its licence says otherwise; the full amount entered is credited; the money is Flexsource's own, so it goes with no subaccount and
	no split, and is credited here, never shared with an estate or forwarded to its site."""

	TERMS = {**core.default_terms("flow"), "licensed_units": 20, "unit_price": 1000, "onboarding_fee": 0}

	def setUp(self):
		super().setUp()
		self.licence("alpha", "alpha.example.com", None, issued="2027-02-01T00:00:00Z", plan="flow", terms=self.TERMS)

	def start(self, ref="ALP-TOPUP-1", amount=10_000, **extra):
		body = {"reference": ref, "amount": amount, "email": "fin@example.com", "account_environment": "sandbox", "callback_url": "https://x/y"}
		return self.api("post", "/v1/topup", account_env=None, body={**body, **extra})

	def sent(self):
		return [c for c in self.fake.calls if c[1] == "/transaction/initialize"][-1][2]

	def paid(self, ref="ALP-TOPUP-1", amount=1_025_381, status="success", event="charge.success"):
		return self.webhook({"event": event, "data": {"id": 9, "status": status, "reference": ref, "amount": amount, "currency": "NGN", "fees": 25_381}})

	def balance(self):
		return self.h.ledger.wallet_balance("alpha", "test")

	def test_the_quote_adds_paystacks_fee_on_top(self):
		r = self.api("post", "/v1/topup/quote", body={"amount": 10_000})
		out = r.get_json()
		self.assertEqual((r.status_code, out["credited"], out["bearer"]), (200, 10000.0, "client"))
		self.assertAlmostEqual(out["fee"], 253.82, delta=0.02)
		self.assertAlmostEqual(out["total"], 10253.82, delta=0.02)

	def test_a_licence_can_waive_the_fee(self):
		self.licence("alpha", "alpha.example.com", None, issued="2027-03-01T00:00:00Z", plan="flow", terms={**self.TERMS, "topup_fee_bearer": "flexsource"})
		out = self.api("post", "/v1/topup/quote", body={"amount": 10_000}).get_json()
		self.assertEqual((out["credited"], out["fee"], out["total"], out["bearer"]), (10000.0, 0.0, 10000.0, "flexsource"))
		self.start()
		self.assertEqual(self.sent()["amount"], 1_000_000)  # no fee on top: the client pays what it entered

	def test_amounts_are_limited_and_must_be_numbers(self):
		for amount in (999, 0, -5, 100_000_001, "lots", None):
			with self.subTest(amount=amount):
				self.assertEqual(self.api("post", "/v1/topup/quote", body={"amount": amount}).status_code, 400)
				self.assertEqual(self.start(amount=amount).status_code, 400)
		self.assertEqual([c for c in self.fake.calls if c[1] == "/transaction/initialize"], [])

	def test_the_checkout_is_for_the_total_with_no_subaccount_and_no_split(self):
		r = self.start()
		self.assertEqual(r.status_code, 200, r.get_json())
		out = r.get_json()
		self.assertEqual((out["authorization_url"], out["credited"]), ("https://checkout.paystack.com/x", 10000.0))
		request = self.sent()
		self.assertEqual((request["amount"], request["currency"], request["channels"]), (1_025_381, "NGN", ["card"]))
		for absent in ("subaccount", "transaction_charge", "bearer", "split_code", "split"):
			self.assertNotIn(absent, request)  # Flexsource's own prepaid fees: the main account, nothing else
		self.assertEqual(request["metadata"]["purpose"], "licence_topup")
		self.assertEqual(self.h.ledger.topup("ALP-TOPUP-1")["net"], 1_000_000)
		self.assertEqual(self.balance(), 0)  # nothing is credited until Paystack confirms

	def test_only_a_clients_own_top_up_reference(self):
		for ref in ("BET-TOPUP-1", "ALP-U1-5", "ALP-TOPUP", "ZZZ-TOPUP-1"):
			with self.subTest(ref=ref):
				self.assertEqual(self.start(ref=ref).status_code, 403)
		self.assertEqual(self.start(account_environment="live").status_code, 409)  # the environment checks of 3b
		self.assertEqual([c for c in self.fake.calls if c[1] == "/transaction/initialize"], [])

	def test_a_client_without_licence_terms_has_nothing_to_top_up(self):
		self.licence("alpha", "alpha.example.com", "2027-12-31", issued="2027-04-01T00:00:00Z")  # a licence from before plans, now the newest
		self.assertEqual(self.start().status_code, 409)

	def test_success_credits_the_amount_entered_once_and_is_not_forwarded_or_shared(self):
		self.start()
		self.paid()
		self.assertEqual(self.balance(), 1_000_000)  # the 10,000 that was entered, not the total that was paid
		self.paid()  # Paystack sends it again
		self.assertEqual(self.balance(), 1_000_000)
		self.assertEqual([(e["kind"], e["category"], e["reference"]) for e in self.h.ledger.wallet_entries("alpha", "test")], [("credit", "topup", "ALP-TOPUP-1")])
		self.assertEqual(self.site.posts, [])  # an estate's site never hears of it
		self.assertIsNone(self.h.ledger.share("ALP-TOPUP-1"))  # and it is not an estate's share
		self.assertEqual(self.h.ledger.open_alerts(), [])

	def test_a_wrong_amount_a_failure_or_an_unknown_reference_credits_nothing(self):
		self.start()
		self.paid(amount=1_000_000)  # paid less than the quoted total
		self.assertEqual(self.balance(), 0)
		self.assertEqual(self.h.ledger.open_alerts()[0]["kind"], "payment mismatch")
		self.paid(status="failed", event="charge.failed")
		self.assertEqual(self.balance(), 0)
		self.paid(ref="ALP-TOPUP-NEVER")  # never started here: an ordinary unknown reference, not credited
		self.assertEqual(self.balance(), 0)

	def test_the_payer_returning_is_credited_without_waiting_for_the_webhook(self):
		self.start()
		self.fake.verify["ALP-TOPUP-1"] = {"status": "success", "reference": "ALP-TOPUP-1", "amount": 1_025_381, "currency": "NGN"}
		out = self.api("get", "/v1/topup/verify/ALP-TOPUP-1").get_json()
		self.assertEqual((out["status"], out["credited"], out["new"]), ("success", True, True))
		self.assertEqual(self.balance(), 1_000_000)
		again = self.api("get", "/v1/topup/verify/ALP-TOPUP-1").get_json()
		self.assertEqual((again["credited"], again["new"]), (True, False))
		self.paid()  # and the webhook after it: still once
		self.assertEqual(self.balance(), 1_000_000)

	def test_verify_refuses_what_is_not_this_clients_top_up(self):
		self.assertEqual(self.api("get", "/v1/topup/verify/ALP-TOPUP-9").status_code, 404)
		self.assertEqual(self.api("get", "/v1/topup/verify/BET-TOPUP-1").status_code, 403)

	def test_a_top_up_is_credited_on_the_environment_it_was_paid_on(self):
		self.start()
		self.go_live("alpha")
		self.paid()  # a test event for a tenant that is now on live: refused as any mismatch
		self.assertEqual(self.h.ledger.wallet_balance("alpha", "live"), 0)
		self.assertEqual(self.balance(), 0)


class TestStatements(HooksBase):
	"""Licence wallet spec section 7 and the VAT settings (Gabriel, 24 Dec): a monthly statement that reconciles to the kobo, and an
	invoice with a sequential number for the month's charges only (sweeps, top-ups and adjustments are not charges)."""

	TERMS = {**core.default_terms("flow"), "licensed_units": 20, "unit_price": 1000, "onboarding_fee": 0}

	def setUp(self):
		super().setUp()
		self.licence("alpha", "alpha.example.com", None, issued="2027-01-02T00:00:00Z", plan="flow", terms=self.TERMS)
		self.vat(tax_id="TIN-123456")  # registered, prices before VAT (the default regime)

	def at(self, y, m, d, hh=12, mm=0):
		import datetime as dt
		from estavo_hooks import jobs
		return dt.datetime(y, m, d, hh, mm, tzinfo=jobs.LAGOS)

	def entry(self, when, kind, category, naira, reference="", client="alpha"):
		self.h.ledger._write("insert into wallet_entries (at, client, environment, kind, category, amount, reference, reason, by) values (?,?,?,?,?,?,?,?,?)",
		                     (when.timestamp(), client, "test", kind, category, int(round(naira * 100)), reference, "test", "test"))

	def february(self, client="alpha", vat=True):
		"""January's prepayment, then February: subscription 20,000 and a true-up 3,000 (each with 7.5% VAT beside it when `vat`), a top-up,
		three sweeps and an adjustment."""
		self.entry(self.at(2027, 1, 10), "credit", "onboarding_prepayment", 90_000, client=client)
		self.entry(self.at(2027, 2, 1, 0, 30), "debit", "subscription", 20_000, "2027-02", client)
		self.entry(self.at(2027, 2, 1, 0, 30), "debit", "true_up", 3_000, "2027-01", client)
		if vat:
			self.entry(self.at(2027, 2, 1, 0, 30), "debit", "vat", 1_500, "subscription:2027-02", client)
			self.entry(self.at(2027, 2, 1, 0, 30), "debit", "vat", 225, "true_up:2027-01", client)
		self.entry(self.at(2027, 2, 5), "credit", "topup", 50_000, "ALP-TOPUP-1", client)
		for i in range(3):
			self.entry(self.at(2027, 2, 9 + i), "credit", "sweep", 100, f"ALP-S{i}", client)
		self.entry(self.at(2027, 2, 20), "debit", "adjustment", 500, "", client)

	def issue(self, period="2027-02", now=None, client="alpha"):
		from estavo_hooks import statements
		return statements.issue(self.h.ledger, client, "test", period, client_name="Alpha Estate", now=now or self.at(2027, 3, 1, 0, 30))

	def snap(self, row):
		import json
		return json.loads(row["snapshot"])

	def test_opening_plus_credits_minus_debits_is_the_closing_balance(self):
		self.february()
		s = self.snap(self.issue()[0])
		self.assertEqual((s["opening"], s["credits"], s["debits"], s["closing"]), (9_000_000, 5_030_000, 2_522_500, 11_507_500))
		self.assertEqual(s["opening"] + s["credits"] - s["debits"], s["closing"])
		sweeps = [g for g in s["lines"] if g["category"] == "sweep"][0]
		self.assertEqual((sweeps["count"], sweeps["amount"]), (3, 30_000))

	def test_on_top_of_the_price_the_invoice_is_a_tax_invoice_with_net_vat_gross_and_the_tax_id(self):
		self.february()
		row, created = self.issue()
		inv = self.snap(row)["invoice"]
		self.assertTrue(created)
		self.assertEqual((inv["title"], inv["tax_id"], inv["rate"]), ("Tax Invoice", "TIN-123456", "7.5"))
		self.assertEqual((inv["net"], inv["vat"], inv["gross"]), (2_300_000, 172_500, 2_472_500))  # not the sweeps, the top-up or the adjustment
		self.assertEqual({i["label"] for i in inv["items"]}, {"Subscription", "Unit true-up"})

	def test_with_the_vat_inside_the_price_it_is_extracted(self):
		self.vat(inclusive=True, tax_id="TIN-123456")
		self.february(vat=False)
		inv = self.snap(self.issue()[0])["invoice"]
		self.assertEqual((inv["title"], inv["net"], inv["vat"], inv["gross"]), ("Tax Invoice", 2_139_535, 160_465, 2_300_000))

	def test_not_registered_means_an_invoice_with_no_vat_and_no_tax_id(self):
		self.vat(registered=False)
		self.february(vat=False)
		snapshot = self.snap(self.issue()[0])
		inv = snapshot["invoice"]
		self.assertEqual((inv["title"], inv["vat"], inv["gross"], inv["tax_id"], inv["rate"]), ("Invoice", 0, 2_300_000, None, None))
		from estavo_hooks import statements
		html = statements.invoice_html(snapshot)
		self.assertNotIn("VAT", html)
		self.assertNotIn("Tax ID", html)
		self.assertEqual(statements.platform_report(self.h.ledger, "2027-02")["vat_payable"], 0)

	def test_a_tax_invoice_is_never_issued_without_a_tax_id_it_is_held_alerted_once_and_issued_when_it_is_set(self):
		from estavo_hooks import jobs, statements
		import json
		other = hooks_app.Ledger(str(self.tmp / "data" / "other.db"))
		self.assertEqual(other.platform_setting_at("flexsource_tax_id", "2030-01-01"), None)
		for key, value in (("vat_registered", True), ("prices_include_vat", False), ("vat_rate", 7.5)):
			other.add_platform_setting(key, json.dumps(value), "2000-01-01", "t", "t")
		self.h.ledger = other
		self.february()
		with self.assertRaises(statements.InvoiceHeld):
			self.issue()
		self.assertEqual((other.statements(), other.query("select * from invoice_numbers")), ([], []))
		jobs.run_all(self.h, self.at(2027, 3, 1, 0, 40))
		jobs.run_all(self.h, self.at(2027, 3, 1, 1, 40))
		held = [a for a in other.open_alerts() if a["kind"] == "invoice_held"]
		self.assertEqual([a["tenant"] for a in held], ["alpha"])  # once, however often the job looks
		self.assertNotIn("2027-02", [r["period"] for r in other.statements()])
		other.add_platform_setting("flexsource_tax_id", json.dumps("TIN-777777"), "2027-03-01", "t", "t")
		jobs.run_all(self.h, self.at(2027, 3, 2))
		row = other.statement("alpha", "test", "2027-02")
		self.assertEqual(self.snap(row)["invoice"]["tax_id"], "TIN-777777")
		self.assertTrue(row["invoice_number"].startswith("FLX-2027-"))

	def test_a_later_change_never_alters_an_issued_invoice(self):
		self.february()
		first = self.issue()[0]
		self.h.ledger.add_platform_setting("flexsource_tax_id", '"TIN-999999"', "2027-03-01", "t", "t")
		self.h.ledger.add_platform_setting("vat_rate", "10", "2027-03-01", "t", "t")
		again, created = self.issue()
		self.assertEqual((created, again["snapshot"]), (False, first["snapshot"]))
		self.assertEqual(self.snap(again)["invoice"]["tax_id"], "TIN-123456")
		self.entry(self.at(2027, 3, 1, 0, 30), "debit", "subscription", 20_000, "2027-03")
		self.entry(self.at(2027, 3, 1, 0, 30), "debit", "vat", 2_000, "subscription:2027-03")
		march = self.snap(self.issue("2027-03", self.at(2027, 4, 1, 0, 30))[0])["invoice"]
		self.assertEqual((march["tax_id"], march["rate"], march["vat"]), ("TIN-999999", "10.0", 200_000))

	def test_a_change_applies_from_next_month_never_to_a_month_already_begun(self):
		import datetime as dt
		from estavo_hooks import platform_settings as ps
		today = dt.date(2027, 3, 15)
		with self.assertRaises(ps.SettingError):
			ps.set_setting(self.h.ledger, "vat_rate", "10", effective_from=dt.date(2027, 3, 15), today=today, by="g", reason="rate change")
		with self.assertRaises(ps.SettingError):
			ps.set_setting(self.h.ledger, "vat_rate", "10", effective_from=dt.date(2027, 4, 1), today=today, by="g", reason="")
		with self.assertRaises(ps.SettingError):
			ps.set_setting(self.h.ledger, "vat_rate", "abc", effective_from=dt.date(2027, 4, 1), today=today, by="g", reason="rate change")
		with self.assertRaises(ps.SettingError):
			ps.set_setting(self.h.ledger, "colour", "red", effective_from=dt.date(2027, 4, 1), today=today, by="g", reason="rate change")
		ps.set_setting(self.h.ledger, "vat_rate", "10", effective_from=dt.date(2027, 4, 1), today=today, by="gabriel", reason="rate change")
		self.assertEqual(ps.vat_for(self.h.ledger, "2027-03-01").rate, 7.5)
		self.assertEqual(ps.vat_for(self.h.ledger, "2027-04-01").rate, 10.0)
		ps.set_setting(self.h.ledger, "flexsource_tax_id", "TIN-424242", effective_from=today, today=today, by="gabriel", reason="corrected")  # only printed: from today
		self.assertEqual(ps.vat_for(self.h.ledger, "2027-03-01", "2027-03-16").tax_id, "TIN-424242")
		self.assertEqual(ps.vat_for(self.h.ledger, "2027-03-01", "2027-03-14").tax_id, "TIN-123456")
		who = [(r["key"], r["by"], r["reason"]) for r in self.h.ledger.platform_setting_rows() if r["by"] == "gabriel"]
		self.assertEqual(who, [("vat_rate", "gabriel", "rate change"), ("flexsource_tax_id", "gabriel", "corrected")])  # the audit trail

	def test_settings_cannot_be_edited_or_removed(self):
		import sqlite3
		for sql in ("update platform_settings set value = '1'", "delete from platform_settings"):
			with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
				self.h.ledger._write(sql)

	def test_the_credit_is_debited_the_price_plus_vat_and_the_client_is_asked_to_prepay_the_gross(self):
		from estavo_hooks import jobs
		terms = {**self.TERMS, "onboarding_fee": 50_000}
		self.licence("alpha", "alpha.example.com", None, issued="2027-02-01T00:00:00Z", plan="flow", terms=terms)
		self.entry(self.at(2027, 1, 10), "credit", "onboarding_prepayment", 100_000)  # the gross prepayment is 50,000 + 2 x 20,000 + 7.5% = 96,750
		jobs.run_all(self.h, self.at(2027, 2, 20))
		got = sorted((e["category"], e["reference"], e["amount"]) for e in self.h.ledger.wallet_entries("alpha", "test", 50) if e["kind"] == "debit")
		self.assertEqual(got, [("onboarding_fee", "onboarding", 5_000_000), ("subscription", "2027-02", 2_000_000),
		                       ("vat", "onboarding_fee:onboarding", 375_000), ("vat", "subscription:2027-02", 150_000)])
		self.assertEqual(self.h.ledger.wallet_balance("alpha", "test"), 10_000_000 - 5_000_000 - 375_000 - 2_000_000 - 150_000)
		jobs.run_all(self.h, self.at(2027, 2, 21))  # again: nothing doubles
		self.assertEqual(len(self.h.ledger.wallet_entries("alpha", "test", 50, "vat")), 2)
		from estavo_hooks import wallet
		summary = wallet.summary(self.h.ledger, "alpha", "test", "flow", terms)
		self.assertEqual((summary["required_prepayment"], summary["expected_monthly_charge"]), (96_750.0, 21_500.0))

	def test_numbers_run_in_one_sequence_for_the_year_across_clients_and_months(self):
		self.february()
		self.february("beta")
		a, b = self.issue(client="alpha")[0], self.issue(client="beta")[0]
		self.assertEqual((a["invoice_number"], b["invoice_number"]), ("FLX-2027-000001", "FLX-2027-000002"))
		self.entry(self.at(2027, 3, 1, 0, 30), "debit", "subscription", 20_000, "2027-03")
		self.assertEqual(self.issue("2027-03", self.at(2027, 4, 1, 0, 30))[0]["invoice_number"], "FLX-2027-000003")
		self.entry(self.at(2028, 1, 1, 0, 30), "debit", "subscription", 20_000, "2028-01")
		self.assertEqual(self.issue("2028-01", self.at(2028, 2, 1, 0, 30))[0]["invoice_number"], "FLX-2028-000001")

	def test_issuing_again_changes_nothing_and_a_month_without_charges_takes_no_number(self):
		self.february()
		first = self.issue()[0]
		again, created = self.issue()
		self.assertEqual((created, again["invoice_number"], again["snapshot"]), (False, first["invoice_number"], first["snapshot"]))
		self.entry(self.at(2027, 4, 3), "credit", "topup", 1_000, "ALP-TOPUP-2")
		quiet, created = self.issue("2027-04", self.at(2027, 5, 1, 0, 30))
		self.assertEqual((created, quiet["invoice_number"], self.snap(quiet)["invoice"]), (True, None, None))
		self.entry(self.at(2027, 5, 1, 0, 30), "debit", "subscription", 20_000, "2027-05")
		self.assertEqual(self.issue("2027-05", self.at(2027, 6, 1, 0, 30))[0]["invoice_number"], "FLX-2027-000002")

	def test_a_statement_cannot_be_edited_or_removed(self):
		import sqlite3
		self.february()
		self.issue()
		for sql in ("update statements set snapshot = 'x'", "delete from statements", "delete from invoice_numbers", "update invoice_numbers set number = 'x'"):
			with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
				self.h.ledger._write(sql)

	def test_the_monthly_job_issues_each_closed_month_once_after_the_days_debits(self):
		from estavo_hooks import jobs
		self.february()
		# (the job's own debits are stamped with the real clock, long before these 2027 entries, so only the months of 2027 are looked at)
		def issued():
			return {r["period"]: r["invoice_number"] for r in self.h.ledger.statements() if r["period"] >= "2027-01"}
		self.assertEqual(issued(), {})
		jobs.run_all(self.h, self.at(2027, 3, 1, 0, 10))  # before 00:30 on the 1st February is not yet closed; January is
		self.assertEqual(list(issued()), ["2027-01"])
		jobs.run_all(self.h, self.at(2027, 3, 1, 0, 40))
		self.assertEqual(sorted(issued()), ["2027-01", "2027-02"])
		self.assertIsNone(issued()["2027-01"])
		self.assertTrue(issued()["2027-02"].startswith("FLX-2027-"))
		before = len(self.h.ledger.statements())
		jobs.run_all(self.h, self.at(2027, 3, 2))
		self.assertEqual(len(self.h.ledger.statements()), before)

	def test_the_platform_ledger_shows_credit_received_income_and_vat_payable(self):
		from estavo_hooks import statements
		self.february()
		self.issue()
		self.assertEqual(statements.platform_report(self.h.ledger, "2027-02"),
		                 {"period": "2027-02", "credit_received_liability": 5_030_000, "income_recognised": 2_300_000, "vat_payable": 172_500, "invoices": 1})

	def test_the_documents_are_pdfs(self):
		self.february()
		self.issue()
		for doc in ("statement", "invoice"):
			r = self.api("get", f"/v1/statements/2027-02/{doc}", account_env=None)
			self.assertEqual((r.status_code, r.content_type, r.data[:4]), (200, "application/pdf", b"%PDF"))
		self.assertEqual(self.api("get", "/v1/statements/2027-02/other", account_env=None).status_code, 404)
		self.assertEqual(self.api("get", "/v1/statements/2027-03/statement", account_env=None).status_code, 404)
		self.assertEqual([s["invoice_number"] for s in self.api("get", "/v1/statements", account_env=None).get_json()["statements"]], ["FLX-2027-000001"])

	def test_the_tax_invoice_shows_its_title_number_tax_id_and_the_split(self):
		from estavo_hooks import statements
		self.february()
		html = statements.invoice_html(self.snap(self.issue()[0]))
		for text in ("Tax Invoice", "FLX-2027-000001", "Tax ID: TIN-123456", "VAT at 7.5%", "₦23,000.00", "₦1,725.00", "₦24,725.00"):
			self.assertIn(text, html)


class TestTopUpReceipts(HooksBase):
	"""Q50 (Gabriel, 24 Dec): a receipt for licence credit per top-up payment, with the amount, the date, the payment's reference and the
	new balance; not a tax invoice. Sweeps get no individual receipts: the monthly statement itemises them with a total."""

	TERMS = {**core.default_terms("flow"), "licensed_units": 20, "unit_price": 1000, "onboarding_fee": 0}

	def setUp(self):
		super().setUp()
		self.licence("alpha", "alpha.example.com", None, issued="2027-01-02T00:00:00Z", plan="flow", terms=self.TERMS)

	def credit(self, category, naira, reference):
		from estavo_hooks import wallet
		return wallet.post(self.h.ledger, "alpha", "test", "credit", category, naira, reference=reference, by="test")[0]

	def issue(self):
		from estavo_hooks import statements
		return statements.issue_receipts(self.h.ledger, "alpha", "test", client_name="Alpha Estate")

	def test_each_topup_gets_one_numbered_receipt_with_the_balance_it_left(self):
		import json
		from estavo_hooks import wallet
		self.credit("onboarding_prepayment", 90_000, "ob")
		first = self.credit("topup", 5_000, "ALP-TOPUP-1")
		wallet.post(self.h.ledger, "alpha", "test", "debit", "subscription", 2_000, reference="2027-03", by="job")
		self.credit("topup", 10_000, "ALP-TOPUP-2")
		numbers = self.issue()
		self.assertEqual(len(numbers), 2)
		self.assertTrue(numbers[0].startswith("RCT-") and numbers[0].endswith("000001"))
		self.assertEqual(self.issue(), [])  # once
		rows = {json.loads(r["snapshot"])["reference"]: json.loads(r["snapshot"]) for r in self.h.ledger.receipts("alpha", "test")}
		self.assertEqual((rows["ALP-TOPUP-1"]["amount"], rows["ALP-TOPUP-1"]["balance_after"]), (500_000, 9_500_000 + 0))
		self.assertEqual((rows["ALP-TOPUP-2"]["amount"], rows["ALP-TOPUP-2"]["balance_after"]), (1_000_000, 10_300_000))

	def test_sweeps_and_prepayments_get_no_receipt(self):
		self.credit("sweep", 300, "ALP-S1")
		self.credit("onboarding_prepayment", 90_000, "ob")
		self.assertEqual(self.issue(), [])

	def test_receipts_are_pdfs_listed_through_the_api_and_say_they_are_not_a_tax_invoice(self):
		from estavo_hooks import statements
		self.credit("topup", 5_000, "ALP-TOPUP-1")
		listing = self.api("get", "/v1/receipts", account_env=None).get_json()["receipts"]
		self.assertEqual([(r["amount"], r["reference"]) for r in listing], [(5000.0, "ALP-TOPUP-1")])
		r = self.api("get", f"/v1/receipts/{listing[0]['number']}", account_env=None)
		self.assertEqual((r.status_code, r.data[:4]), (200, b"%PDF"))
		self.assertEqual(self.api("get", "/v1/receipts/RCT-2027-999999", account_env=None).status_code, 404)
		import json
		html = statements.receipt_html(json.loads(self.h.ledger.receipts("alpha", "test")[0]["snapshot"]))
		for text in ("Receipt for licence credit", "ALP-TOPUP-1", "₦5,000.00", "not a tax invoice"):
			self.assertIn(text, html)

	def test_the_monthly_job_issues_them(self):
		from estavo_hooks import jobs
		self.credit("topup", 5_000, "ALP-TOPUP-1")
		out = {c: d for c, e, d in jobs.run_all(self.h, self.at_now())}
		self.assertEqual(len(out["alpha"]["receipts"]), 1)

	def at_now(self):
		import datetime as dt
		from estavo_hooks import jobs
		return dt.datetime.now(jobs.LAGOS)

	def test_a_receipt_cannot_be_edited_or_removed(self):
		import sqlite3
		self.credit("topup", 5_000, "ALP-TOPUP-1")
		self.issue()
		for sql in ("update receipts set snapshot = 'x'", "delete from receipts"):
			with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
				self.h.ledger._write(sql)


class TestRenewalInvoices(HooksBase):
	"""Milestone 8: the Annual renewal invoice (30 days before the term ends) and the Own maintenance invoice, paid outside the credit."""

	ANNUAL = {**core.default_terms("annual"), "licensed_units": 20, "annual_price": 1_200_000, "term_months": 12, "prepay_discount_percent": 10}
	OWN = {**core.default_terms("perpetual"), "licensed_units": 20, "annual_maintenance": 250_000, "maintenance_paid_until": "2027-12-31"}

	def at(self, y, m, d, hh=12):
		import datetime as dt
		from estavo_hooks import jobs
		return dt.datetime(y, m, d, hh, 0, tzinfo=jobs.LAGOS)

	def annual(self):
		self.licence("alpha", "alpha.example.com", "2027-12-31", issued="2027-01-02T00:00:00Z", plan="annual", terms=self.ANNUAL)

	def own(self):
		self.licence("alpha", "alpha.example.com", None, issued="2027-01-02T00:00:00Z", plan="perpetual", terms=self.OWN)

	def go(self, now):
		from estavo_hooks import jobs
		return {c: d for c, e, d in jobs.run_all(self.h, now)}["alpha"]["renewal_invoice"]

	def invoices(self):
		import json
		return [(r["number"], r["kind"], r["covers_from"], json.loads(r["snapshot"])) for r in self.h.ledger.renewal_invoices("alpha", "test")]

	def test_the_annual_renewal_is_invoiced_thirty_days_before_the_term_ends_at_the_discount_with_vat(self):
		self.vat(tax_id="TIN-123456")
		self.annual()
		self.assertIsNone(self.go(self.at(2027, 11, 30)))  # 31 days before 31 December: not yet
		out = self.go(self.at(2027, 12, 1))
		self.assertEqual((out["kind"], out["covers_from"]), ("renewal", "2028-01-01"))
		(number, kind, covers, snap), = self.invoices()
		inv = snap["invoice"]
		self.assertEqual((inv["title"], inv["net"], inv["vat"], inv["gross"]), ("Tax Invoice", 108_000_000, 8_100_000, 116_100_000))  # 1,200,000 less 10%, plus 7.5%
		self.assertEqual((snap["covers_from"], snap["covers_to"], inv["tax_id"]), ("2028-01-01", "2028-12-31", "TIN-123456"))
		self.assertIsNone(self.go(self.at(2027, 12, 2)))  # once
		self.assertEqual(len(self.invoices()), 1)

	def test_a_24_month_term_takes_the_15_percent_discount_and_covers_two_years(self):
		self.vat(registered=False)
		terms = {**self.ANNUAL, "term_months": 24, "prepay_discount_percent": 15}
		self.licence("alpha", "alpha.example.com", "2028-12-31", issued="2027-01-02T00:00:00Z", plan="annual", terms=terms)
		out = self.go(self.at(2028, 12, 1))
		(number, kind, covers, snap), = self.invoices()
		self.assertEqual((snap["invoice"]["title"], snap["invoice"]["gross"], snap["covers_to"]), ("Invoice", 204_000_000, "2030-12-31"))  # 2 x 1,200,000 less 15%

	def test_the_own_maintenance_is_invoiced_thirty_days_before_it_runs_out(self):
		self.vat(tax_id="TIN-123456")
		self.own()
		self.assertIsNone(self.go(self.at(2027, 11, 30)))
		out = self.go(self.at(2027, 12, 1))
		self.assertEqual((out["kind"], out["covers_from"]), ("maintenance", "2028-01-01"))
		(number, kind, covers, snap), = self.invoices()
		self.assertEqual(snap["invoice"]["gross"], 26_875_000)  # 250,000 + 7.5%
		self.assertEqual(snap["covers_to"], "2028-12-31")

	def test_without_the_tax_id_the_tax_invoice_is_held_and_alerted_once_then_issued(self):
		import json
		other = hooks_app.Ledger(str(self.tmp / "data" / "other.db"))
		for key, value in (("vat_registered", True), ("prices_include_vat", False), ("vat_rate", 7.5)):
			other.add_platform_setting(key, json.dumps(value), "2000-01-01", "t", "t")
		self.h.ledger = other
		self.annual()
		self.assertEqual(self.go(self.at(2027, 12, 1)), {"held": "renewal:2028-01-01"})
		self.assertEqual(self.go(self.at(2027, 12, 2)), {"held": "renewal:2028-01-01"})
		self.assertEqual([(a["kind"], a["reference"]) for a in other.open_alerts()], [("invoice_held", "renewal:2028-01-01")])
		self.assertEqual(other.renewal_invoices("alpha", "test"), [])
		other.add_platform_setting("flexsource_tax_id", json.dumps("TIN-777777"), "2027-12-01", "t", "t")
		self.assertEqual(self.go(self.at(2027, 12, 3))["kind"], "renewal")

	def test_other_plans_and_a_free_licence_get_nothing(self):
		self.licence("alpha", "alpha.example.com", None, issued="2027-01-02T00:00:00Z", plan="flow", terms={**core.default_terms("flow"), "licensed_units": 20})
		self.assertIsNone(self.go(self.at(2027, 12, 1)))
		self.licence("alpha", "alpha.example.com", "2027-12-31", issued="2027-02-02T00:00:00Z", plan="annual", terms={**self.ANNUAL, "annual_price": 0})
		self.assertIsNone(self.go(self.at(2027, 12, 1)))

	def test_documents_listing_payment_and_immutability(self):
		import sqlite3
		self.vat(tax_id="TIN-123456")
		self.annual()
		self.go(self.at(2027, 12, 1))
		listing = self.api("get", "/v1/invoices", account_env=None).get_json()["invoices"]
		self.assertEqual([(i["kind"], i["gross"], i["paid"]) for i in listing], [("renewal", 1_161_000.0, False)])
		number = listing[0]["number"]
		r = self.api("get", f"/v1/invoices/{number}", account_env=None)
		self.assertEqual((r.status_code, r.data[:4]), (200, b"%PDF"))
		self.assertEqual(self.api("get", "/v1/invoices/FLX-2027-999999", account_env=None).status_code, 404)
		from estavo_hooks import cli
		self.assertTrue(cli.run(self.h, ["invoice-paid", number, "--reference", "TRF-1"], by="gabriel")["recorded"])
		self.assertFalse(cli.run(self.h, ["invoice-paid", number, "--reference", "TRF-2"], by="gabriel")["recorded"])
		self.assertTrue(self.api("get", "/v1/invoices", account_env=None).get_json()["invoices"][0]["paid"])
		for sql in ("update renewal_invoices set snapshot = 'x'", "delete from renewal_invoices", "delete from invoice_payments"):
			with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
				self.h.ledger._write(sql)

	def test_the_numbers_share_one_sequence_with_the_monthly_invoices(self):
		self.vat(tax_id="TIN-123456")
		self.annual()
		self.go(self.at(2027, 12, 1))
		from estavo_hooks import statements
		self.h.ledger._write("insert into wallet_entries (at, client, environment, kind, category, amount, reference, reason, by) values (?,?,?,?,?,?,?,?,?)",
		                     (self.at(2027, 11, 1).timestamp(), "alpha", "test", "debit", "whatsapp", 100000, "2027-11", "t", "t"))
		row, _ = statements.issue(self.h.ledger, "alpha", "test", "2027-11", client_name="Alpha", now=self.at(2027, 12, 1))
		self.assertEqual([self.invoices()[0][0], row["invoice_number"]], ["FLX-2027-000001", "FLX-2027-000002"])


class TestASimulatedQuarter(HooksBase):
	"""Milestone 8's integration test: three months of one Flow client through the real jobs on a clock of the test's own - onboarding, the
	subscription and its VAT, a true-up, a top-up with its receipt, sweeps, statements and Tax Invoices - checking that every statement
	reconciles, each month opens where the last closed, and the invoices, receipts and platform books agree with the ledger."""

	TERMS = {**core.default_terms("flow"), "licensed_units": 20, "unit_price": 1000, "onboarding_fee": 50_000}

	def at(self, y, m, d, hh=12, mm=0):
		import datetime as dt
		from estavo_hooks import jobs
		return dt.datetime(y, m, d, hh, mm, tzinfo=jobs.LAGOS)

	def credit(self, when, category, naira, reference):
		self.h.ledger._write("insert into wallet_entries (at, client, environment, kind, category, amount, reference, reason, by) values (?,?,?,?,?,?,?,?,?)",
		                     (when.timestamp(), "alpha", "test", "credit", category, int(round(naira * 100)), reference, "sim", "sim"))

	def test_three_months_reconcile_end_to_end(self):
		import json
		from estavo_hooks import jobs, platform_settings as ps, statements, wallet
		self.licence("alpha", "alpha.example.com", None, issued="2027-01-02T00:00:00Z", plan="flow", terms=self.TERMS)
		self.vat(tax_id="TIN-123456")
		ledger = self.h.ledger
		run = lambda now: {c: d for c, e, d in jobs.run_all(self.h, now)}["alpha"]  # noqa: E731
		# January: the prepayment (gross: 50,000 + 2 x 20,000, plus 7.5% = 96,750), then activation
		self.credit(self.at(2027, 1, 10), "onboarding_prepayment", 100_000, "ob")
		done = run(self.at(2027, 1, 10, 13))
		self.assertEqual(done["onboarding_fee"], 50000.0)
		ledger.add_unit_report("alpha", "test", "2027-01", 18, 22, 20)  # 22 at the peak: 2 units above the licence
		# February 1st: subscription in advance, January's true-up, January's statement
		done = run(self.at(2027, 2, 1, 0, 40))
		self.assertEqual([p for p, _ in done["subscription"]], ["2027-02"])
		self.assertEqual([p for p, _ in done["true_up"]], ["2027-01"])
		ledger.add_unit_report("alpha", "test", "2027-02", 20, 20, 20)
		self.credit(self.at(2027, 2, 5), "topup", 50_000, "ALP-TOPUP-1")
		for i in range(3):
			self.credit(self.at(2027, 2, 9 + i), "sweep", 100, f"ALP-S{i}")
		run(self.at(2027, 2, 15))
		# March 1st
		done = run(self.at(2027, 3, 1, 0, 40))
		self.assertEqual([p for p, _ in done["subscription"]], ["2027-03"])
		self.assertEqual(len(done["receipts"]) + len(ledger.receipts("alpha", "test")) - len(done["receipts"]), 1)
		again = run(self.at(2027, 3, 1, 5))  # a rerun posts and issues nothing more
		self.assertEqual((again["subscription"], again["true_up"], again["statements"], again["receipts"]), ([], [], [], []))
		run(self.at(2027, 4, 1, 0, 40))
		stmts = {r["period"]: json.loads(r["snapshot"]) for r in ledger.query("select * from statements where client = 'alpha' order by period")}
		self.assertEqual(list(stmts), ["2027-01", "2027-02", "2027-03"])
		previous_close = 0
		for period, s in stmts.items():
			self.assertEqual(s["opening"], previous_close, period)  # each month opens where the last closed
			self.assertEqual(s["opening"] + s["credits"] - s["debits"], s["closing"], period)
			previous_close = s["closing"]
			inv = s["invoice"]
			self.assertEqual(inv["net"] + inv["vat"], inv["gross"], period)
			self.assertEqual(inv["vat"], sum(g["amount"] for g in s["lines"] if g["category"] == "vat"), period)
			self.assertLessEqual(abs(inv["vat"] - ps.vat_of(inv["net"], 7.5)), len(inv["items"]), period)  # per-charge rounding only
		self.assertEqual(previous_close, ledger.wallet_balance_before("alpha", "test", self.at(2027, 4, 1, 0, 0).timestamp()))
		jan, feb = stmts["2027-01"]["invoice"], stmts["2027-02"]["invoice"]
		self.assertEqual((jan["net"], jan["vat"]), (5_000_000, 375_000))  # the onboarding fee
		self.assertEqual((feb["net"], feb["vat"]), (2_200_000, 165_000))   # February's subscription 20,000 + January's true-up 2,000
		numbers = [r["invoice_number"] for r in ledger.statements("alpha", "test")]
		self.assertEqual(sorted(numbers), ["FLX-2027-000001", "FLX-2027-000002", "FLX-2027-000003"])
		sweeps = [g for g in stmts["2027-02"]["lines"] if g["category"] == "sweep"][0]
		self.assertEqual((sweeps["count"], sweeps["amount"]), (3, 30_000))  # itemised with a total, no receipts of their own
		self.assertEqual(len(ledger.receipts("alpha", "test")), 1)
		report = statements.platform_report(ledger, "2027-02")
		self.assertEqual((report["income_recognised"], report["vat_payable"]), (feb["net"], feb["vat"]))
		summary = wallet.summary(ledger, "alpha", "test", "flow", self.TERMS)
		self.assertTrue(summary["activated"])


class TestInvoicePayment(HooksBase):
	"""Gabriel, 24 Dec: an Annual renewal or Own maintenance invoice can be paid on Paystack (card or bank transfer) to Flexsource's main account
	with no split; the webhook marks it paid, issues the receipt and queues the licence's renewal. Test and live stay apart as in 3b."""

	ANNUAL = {**core.default_terms("annual"), "licensed_units": 20, "annual_price": 1_200_000, "term_months": 12, "prepay_discount_percent": 10}

	def setUp(self):
		super().setUp()
		self.vat(tax_id="TIN-123456")
		self.licence("alpha", "alpha.example.com", "2027-12-31", issued="2027-01-02T00:00:00Z", plan="annual", terms=self.ANNUAL)
		import datetime as dt
		from estavo_hooks import jobs
		out = {c: d for c, e, d in jobs.run_all(self.h, dt.datetime(2027, 12, 1, 12, tzinfo=jobs.LAGOS))}["alpha"]["renewal_invoice"]
		self.number = out["number"]

	def pay(self, **extra):
		body = {"email": "fin@example.com", "account_environment": "sandbox", "callback_url": "https://x/y", **extra}
		return self.api("post", f"/v1/invoices/{self.number}/pay", account_env=None, body=body)

	def sent(self):
		return [c for c in self.fake.calls if c[1] == "/transaction/initialize"][-1][2]

	def paid_event(self, ref, amount=116_100_000, status="success"):
		return self.webhook({"event": "charge.success", "data": {"id": 9, "status": status, "reference": ref, "amount": amount, "currency": "NGN", "fees": 1000}})

	def test_it_goes_to_the_main_account_with_no_subaccount_and_no_split_for_the_invoices_total(self):
		r = self.pay()
		self.assertEqual((r.status_code, r.get_json()["total"]), (200, 1_161_000.0))
		sent = self.sent()
		self.assertEqual((sent["amount"], sent["channels"]), (116_100_000, ["card", "bank_transfer"]))
		for forbidden in ("subaccount", "split", "transaction_charge", "bearer"):
			self.assertNotIn(forbidden, sent)
		self.assertTrue(sent["reference"].startswith("ALP-INVPAY-"))
		self.assertEqual(sent["metadata"]["invoice"], self.number)

	def test_the_webhook_marks_it_paid_issues_the_receipt_and_queues_the_renewal_once(self):
		ref = self.pay().get_json()["reference"]
		self.paid_event(ref)
		self.paid_event(ref)  # replayed
		listing = self.api("get", "/v1/invoices", account_env=None).get_json()["invoices"]
		self.assertTrue(listing[0]["paid"])
		receipts = self.api("get", "/v1/receipts", account_env=None).get_json()["receipts"]
		self.assertEqual([(r["invoice_number"], r["amount"], r["balance_after"]) for r in receipts], [(self.number, 1_161_000.0, None)])
		waiting = self.h.ledger.renewals_waiting()
		self.assertEqual([(w["number"], w["covers_from"], w["covers_to"]) for w in waiting], [(self.number, "2028-01-01", "2028-12-31")])
		self.assertEqual(self.h.ledger.wallet_balance("alpha", "test"), 0)  # it is not a top-up: the credit is untouched
		self.assertEqual(self.pay().status_code, 409)  # a paid invoice cannot be paid again

	def test_a_different_amount_is_an_alert_and_settles_nothing(self):
		ref = self.pay().get_json()["reference"]
		self.paid_event(ref, amount=100)
		self.assertFalse(self.api("get", "/v1/invoices", account_env=None).get_json()["invoices"][0]["paid"])
		self.assertEqual([a["kind"] for a in self.h.ledger.open_alerts()], ["payment mismatch"])

	def test_the_payers_return_settles_it_without_the_webhook(self):
		ref = self.pay().get_json()["reference"]
		self.fake.verify[ref] = {"id": 9, "status": "success", "reference": ref, "amount": 116_100_000, "currency": "NGN"}
		r = self.api("get", f"/v1/invoice-pay/verify/{ref}", account_env=None)
		self.assertEqual((r.status_code, r.get_json()["paid"]), (200, True))
		self.assertTrue(self.api("get", "/v1/invoices", account_env=None).get_json()["invoices"][0]["paid"])

	def test_test_and_live_stay_apart(self):
		self.assertEqual(self.pay(account_environment="production").status_code, 409)  # the site's account is not the tenant's environment
		self.assertEqual(self.api("post", "/v1/invoices/FLX-2027-999999/pay", account_env=None, body={"email": "a@b.c", "account_environment": "sandbox"}).status_code, 404)

	def test_the_master_can_still_record_a_bank_transfer_which_settles_the_same_way(self):
		from estavo_hooks import cli
		out = cli.run(self.h, ["invoice-paid", self.number, "--reference", "TRF-1"], by="gabriel")
		self.assertEqual((out["recorded"], out["receipt_new"], out["renewal_queued"]), (True, True, True))
		again = cli.run(self.h, ["invoice-paid", self.number, "--reference", "TRF-2"], by="gabriel")
		self.assertEqual((again["recorded"], again["receipt_new"], again["renewal_queued"]), (False, False, False))
		self.assertEqual(len(self.h.ledger.renewals_waiting()), 1)
		due = cli.run(self.h, ["renewals-due"])
		self.assertEqual([d["number"] for d in due], [self.number])
		cli.run(self.h, ["renewal-done", self.number, "--serial", "L-1"])
		self.assertEqual(cli.run(self.h, ["renewals-due"]), [])

	def test_the_receipt_is_a_pdf_that_names_the_invoice(self):
		from estavo_hooks import statements
		self.paid_event(self.pay().get_json()["reference"])
		import json
		row = self.h.ledger.receipts("alpha", "test")[0]
		html = statements.receipt_html(json.loads(row["snapshot"]))
		for text in ("Receipt for invoice payment", self.number, "₦1,161,000.00"):
			self.assertIn(text, html)
		r = self.api("get", f"/v1/receipts/{row['number']}", account_env=None)
		self.assertEqual((r.status_code, r.data[:4]), (200, b"%PDF"))


class TestInvoiceReminders(HooksBase):
	"""Gabriel, 24 Dec: an unpaid renewal or maintenance invoice is chased at 14 days, 7 days and on the day the term ends, then a notice that
	grace has started; nothing once it is paid."""

	ANNUAL = {**core.default_terms("annual"), "licensed_units": 20, "annual_price": 1_200_000, "term_months": 12, "prepay_discount_percent": 10}

	def setUp(self):
		super().setUp()
		self.vat(tax_id="TIN-123456")
		self.licence("alpha", "alpha.example.com", "2027-12-31", issued="2027-01-02T00:00:00Z", plan="annual", terms=self.ANNUAL)

	def go(self, y, m, d):
		import datetime as dt
		from estavo_hooks import jobs
		return {c: x for c, e, x in jobs.run_all(self.h, dt.datetime(y, m, d, 12, tzinfo=jobs.LAGOS))}["alpha"]

	def stages(self):
		inv = self.api("get", "/v1/invoices", account_env=None).get_json()["invoices"]
		return inv[0]["reminders"] if inv else None

	def test_each_stage_is_recorded_once_on_its_day(self):
		self.go(2027, 12, 1)  # invoiced (30 days out)
		self.assertEqual(self.stages(), [])
		self.go(2027, 12, 16)
		self.assertEqual(self.stages(), [])
		self.assertEqual(self.go(2027, 12, 17)["reminders"][0][1], "d14")
		self.go(2027, 12, 17)
		self.assertEqual(self.go(2027, 12, 24)["reminders"][0][1], "d7")
		self.assertEqual(self.go(2027, 12, 31)["reminders"][0][1], "d0")
		self.assertEqual(self.go(2028, 1, 1)["reminders"][0][1], "grace")
		self.assertEqual(self.go(2028, 1, 2)["reminders"], [])
		self.assertEqual(self.stages(), ["d14", "d7", "d0", "grace"])

	def test_a_late_look_sends_only_the_stage_it_has_reached(self):
		self.go(2027, 12, 1)
		self.assertEqual(self.go(2027, 12, 28)["reminders"][0][1], "d7")  # not d14 as well
		self.assertEqual(self.stages(), ["d7"])

	def test_nothing_more_once_it_is_paid(self):
		from estavo_hooks import cli
		self.go(2027, 12, 1)
		self.go(2027, 12, 17)
		number = self.api("get", "/v1/invoices", account_env=None).get_json()["invoices"][0]["number"]
		cli.run(self.h, ["invoice-paid", number, "--reference", "TRF-1"], by="g")
		self.assertEqual(self.go(2027, 12, 24)["reminders"], [])
		self.assertEqual(self.go(2028, 1, 1)["reminders"], [])
		self.assertEqual(self.stages(), ["d14"])

	def test_the_stage_rule(self):
		import datetime as dt
		from estavo_hooks import renewals
		end = dt.date(2027, 12, 31)
		got = {d: renewals.stage_for(end, end + dt.timedelta(days=d)) for d in (-15, -14, -8, -7, -1, 0, 1, 9)}
		self.assertEqual(got, {-15: None, -14: "d14", -8: "d14", -7: "d7", -1: "d7", 0: "d0", 1: "grace", 9: "grace"})


class TestConsoleReadOnlyViews(HooksBase):
	"""Console v1: the Master console's own credential reads every client's credit, documents and the platform settings; a tenant's
	credential cannot reach those views, and the console's cannot reach a tenant's own endpoints (spec 4.2)."""
	CONSOLE = "master.admin.flexsource.internal"

	def setUp(self):
		super().setUp()
		(self.tmp / f"secrets/sites/{self.CONSOLE}.token").write_text("console-token-789")

	def console(self, path, token="console-token-789", site=None):
		return self.internal.get(path, headers={"X-Estavo-Site": site or self.CONSOLE, "Authorization": f"Bearer {token}"})

	def test_the_console_lists_every_client_with_its_credit(self):
		r = self.console("/v1/console/clients")
		self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
		rows = {c["id"]: c for c in r.json["clients"]}
		self.assertEqual(set(rows), {"alpha", "beta"})
		self.assertEqual(rows["alpha"]["split_status"], "active")
		self.assertIn("balance", rows["alpha"])
		self.assertEqual(rows["alpha"]["licence_status"], "active")

	def test_one_client_in_full(self):
		r = self.console("/v1/console/c/alpha")
		self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
		for key in ("licence", "wallet", "statements", "invoices", "receipts", "alerts"):
			self.assertIn(key, r.json)
		self.assertTrue(r.json["licence"]["present"])
		self.assertEqual(self.console("/v1/console/c/nobody").status_code, 404)

	def test_platform_settings_books_and_alerts(self):
		self.vat(registered=True, tax_id="TIN-123456")
		r = self.console("/v1/console/platform")
		self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
		self.assertTrue(r.json["settings"]["in_force"]["registered"])
		self.assertIn("books", r.json)
		self.assertIn("alerts", r.json)

	def test_a_tenant_credential_cannot_read_the_console_views(self):
		for path in ("/v1/console/clients", "/v1/console/platform", "/v1/console/c/beta"):
			self.assertEqual(self.console(path, token="alpha-token-123", site="alpha.example.com").status_code, 401, path)

	def test_the_console_credential_cannot_use_a_tenants_endpoints(self):
		for path in ("/v1/wallet", "/v1/status", "/v1/statements"):
			self.assertEqual(self.console(path).status_code, 401, path)

	def test_a_wrong_or_missing_console_token_is_refused(self):
		self.assertEqual(self.console("/v1/console/clients", token="nope").status_code, 401)
		(self.tmp / f"secrets/sites/{self.CONSOLE}.token").unlink()
		self.assertEqual(self.console("/v1/console/clients").status_code, 401)

	def test_the_views_only_read(self):
		before = self.h.ledger.query("select count(*) n from wallet_entries")[0]["n"] if self._has("wallet_entries") else 0
		for path in ("/v1/console/clients", "/v1/console/platform", "/v1/console/c/alpha"):
			self.assertEqual(self.console(path).status_code, 200)
		after = self.h.ledger.query("select count(*) n from wallet_entries")[0]["n"] if self._has("wallet_entries") else 0
		self.assertEqual(before, after)
		self.assertEqual(self.internal.post("/v1/console/clients", headers={"X-Estavo-Site": self.CONSOLE, "Authorization": "Bearer console-token-789"}).status_code, 404)

	def _has(self, table):
		return bool(self.h.ledger.query("select 1 from sqlite_master where name = ?", (table,)))


class TestAfterARestore(HooksBase):
	"""Runbook section 6: numbers already sent to clients are never issued twice, and Paystack payments a restored ledger lost are found
	and re-applied once."""

	def test_a_floor_keeps_numbers_above_what_was_already_issued(self):
		led = self.h.ledger
		first = led.issue_receipt(1, "alpha", "test", {}, 2027)[0]["number"]
		self.assertEqual(first, "RCT-2027-000001")
		led.set_number_floor("RCT", 2027, 40, "tester", "restored to 3 Jan; 40 were sent")
		self.assertEqual(led.issue_receipt(2, "alpha", "test", {}, 2027)[0]["number"], "RCT-2027-000041")
		self.assertEqual(led.issue_receipt(3, "alpha", "test", {}, 2028)[0]["number"], "RCT-2028-000001")  # another year: its own series

	def test_a_floor_below_the_highest_issued_changes_nothing_and_flx_is_a_separate_series(self):
		led = self.h.ledger
		led.set_number_floor("FLX", 2027, 5, "tester", "reason given")
		a = led.issue_renewal_invoice("alpha", "test", "renewal", "2027-02-01", {"invoice": {}}, 2027)[0]["number"]
		b = led.issue_renewal_invoice("beta", "test", "renewal", "2027-02-01", {"invoice": {}}, 2027)[0]["number"]
		self.assertEqual((a, b), ("FLX-2027-000006", "FLX-2027-000007"))
		led.set_number_floor("FLX", 2027, 3, "tester", "a lower one")
		c = led.issue_renewal_invoice("alpha", "test", "maintenance", "2027-03-01", {"invoice": {}}, 2027)[0]["number"]
		self.assertEqual(c, "FLX-2027-000008")
		self.assertEqual(led.issue_receipt(9, "alpha", "test", {}, 2027)[0]["number"], "RCT-2027-000001")  # RCT is not affected by an FLX floor

	def test_floors_are_checked_and_never_edited(self):
		led = self.h.ledger
		for args in (("XYZ", 2027, 1, "t", "a reason"), ("FLX", 1999, 1, "t", "a reason"), ("FLX", 2027, -1, "t", "a reason"), ("FLX", 2027, 1, "t", "")):
			with self.assertRaises(ValueError):
				led.set_number_floor(*args)
		led.set_number_floor("FLX", 2027, 9, "t", "a reason")
		with self.assertRaises(sqlite3.DatabaseError):
			led._write("update number_floors set floor = 0")
		with self.assertRaises(sqlite3.DatabaseError):
			led._write("delete from number_floors")
		self.assertEqual(led.highest_numbers(), {})

	def lost(self, ref, sub="ACCT_alpha"):
		return self.charge(ref, sub=sub)["data"]

	def test_reconcile_lists_what_the_ledger_does_not_have_and_changes_nothing(self):
		self.fake.txns = [self.lost("ALP-U1-L1"), self.lost("ALP-U1-L2")]
		out = self.h.reconcile("alpha", "2027-01-01")
		self.assertEqual([m["reference"] for m in out["missing"]], ["ALP-U1-L1", "ALP-U1-L2"])
		self.assertEqual(out["applied"], [])
		self.assertEqual(self.fake.listed["status"], "success")
		self.assertEqual(self.h.ledger.query("select count(*) n from events where reference like 'ALP-U1-L%'")[0]["n"], 0)
		self.assertFalse(self.site.posts)

	def test_a_payment_the_ledger_already_has_is_not_missing(self):
		self.webhook(self.charge("ALP-U1-HAVE"))  # arrived normally
		self.fake.txns = [self.lost("ALP-U1-HAVE"), self.lost("ALP-U1-L3")]
		self.assertEqual([m["reference"] for m in self.h.reconcile("alpha", "2027-01-01")["missing"]], ["ALP-U1-L3"])

	def test_only_this_tenants_payments_are_considered(self):
		self.fake.txns = [self.lost("BET-U1-OTHER", sub="ACCT_beta"), self.lost("ALP-U1-MINE"), self.lost("ZZZ-U1-NOBODY")]
		self.assertEqual([m["reference"] for m in self.h.reconcile("alpha", "2027-01-01")["missing"]], ["ALP-U1-MINE"])

	def test_apply_re_applies_each_once_through_the_same_path_as_a_webhook(self):
		self.fake.txns = [self.lost("ALP-U1-R1")]
		out = self.h.reconcile("alpha", "2027-01-01", apply=True)
		self.assertEqual(out["applied"], ["ALP-U1-R1"])
		ev = self.h.ledger.query("select * from events where reference = 'ALP-U1-R1'")
		self.assertEqual((len(ev), ev[0]["valid"], ev[0]["tenant"], ev[0]["ip"]), (1, 1, "alpha", "reconcile"))
		self.assertEqual(len(self.site.posts), 1)  # forwarded to the site that owns the prefix
		self.assertEqual(self.h.ledger.query("select count(*) n from shares where reference = 'ALP-U1-R1'")[0]["n"], 1)
		again = self.h.reconcile("alpha", "2027-01-01", apply=True)  # safe to repeat
		self.assertEqual((again["missing"], again["applied"]), ([], []))
		self.assertEqual(len(self.site.posts), 1)

	def test_an_unknown_tenant_is_refused(self):
		with self.assertRaises(hooks_app.ApiError):
			self.h.reconcile("nobody", "2027-01-01")


class TestClientFacingLabels(unittest.TestCase):
	def test_the_statement_never_says_sweep_to_the_client(self):
		from estavo_hooks import statements as st

		text = " ".join(st.LABELS.values()).lower()
		self.assertNotIn("sweep", text)
		self.assertEqual(st.LABELS["sweep"], "Share of residents' payments")


class TestBankTransferDetails(HooksBase):
	"""26 Dec (Gabriel): where to pay Flexsource by transfer is a platform setting with the same audit rules as the VAT keys, shown to each
	client with its own reference. The values in these tests are obviously not real."""

	def wallet(self, site="alpha.example.com", token="alpha-token-123"):
		r = self.api("get", "/v1/wallet", site=site, token=token)
		self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
		return r.json

	def set(self, key, value, day=TODAY):
		from estavo_hooks import platform_settings as ps

		return ps.set_setting(self.h.ledger, key, value, effective_from=day, today=TODAY, by="tester", reason="test values")

	def all_three(self):
		self.set("bank_name", "Test Bank")
		self.set("bank_account_name", "Test Account Holder")
		self.set("bank_account_number", "0000000000")

	def test_unset_the_wallet_has_no_transfer_box(self):
		self.assertIsNone(self.wallet()["transfer"])

	def test_partly_set_is_still_unset(self):
		self.set("bank_name", "Test Bank")
		self.assertIsNone(self.wallet()["transfer"])

	def test_set_each_client_sees_the_details_and_its_own_reference(self):
		self.all_three()
		a, b = self.wallet()["transfer"], self.wallet("beta.example.com", "beta-token-456")["transfer"]
		self.assertEqual((a["bank"], a["account_name"], a["account_number"]), ("Test Bank", "Test Account Holder", "0000000000"))
		self.assertEqual((a["reference"], b["reference"]), ("ALP-LIC", "BET-LIC"))

	def test_the_values_are_checked(self):
		from estavo_hooks import platform_settings as ps

		for key, bad in (("bank_account_number", "12345"), ("bank_account_number", "12345678901"), ("bank_account_number", "abcdefghij"),
		                 ("bank_name", "X"), ("bank_account_name", "Y" * 90)):
			with self.subTest(key=key, bad=bad), self.assertRaises(ps.SettingError):
				self.set(key, bad)

	def test_a_change_applies_from_the_day_set_like_the_tax_number_and_is_kept_in_the_history(self):
		from estavo_hooks import platform_settings as ps

		self.set("bank_account_number", "0000000000")
		self.set("bank_account_number", "0000000001")  # changed again the same day: allowed, because it is only printed
		self.assertEqual(ps.bank_details(self.h.ledger, TODAY) or {}, {})  # the other two are still unset
		rows = [r for r in ps.snapshot(self.h.ledger, TODAY)["history"] if r["key"] == "bank_account_number"]
		self.assertEqual([r["value"] for r in rows], ["0000000000", "0000000001"])  # shown as a person reads them, without JSON quotes
		self.assertEqual({r["by"] for r in rows}, {"tester"})
