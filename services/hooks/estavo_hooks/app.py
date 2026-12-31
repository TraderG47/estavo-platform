"""estavo-hooks' two listeners (spec 4.1).

* public_app: only POST /paystack/webhook, from Paystack's webhook IPs, with a valid x-paystack-signature. Anything else
  gets the same bare 404. A verified event is stored raw, routed to its tenant by reference prefix (or by DVA account
  number), its shares recorded, and forwarded to the tenant's site signed with that site's credential.
* public_app also serves GET/POST /whatsapp/webhook, Meta's callback for every tenant's number (estavo_hooks.whatsapp).
* internal_app: the API for the tenant sites, on the estavo Docker network only (no published port). Each site
  authenticates with its own token; a reference outside the caller's prefix is refused; new sessions are refused past
  the tenant's licence payment cut-off, without a subaccount, or (on live keys) before it is verified.
"""

import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time

import requests
from werkzeug.exceptions import HTTPException
from werkzeug.routing import Map, Rule
from werkzeug.wrappers import Request, Response

from estavo_hooks import console_api
from estavo_hooks import jobs as jobs_mod
from estavo_hooks import renewals as renewals_mod  # noqa: F401
from estavo_hooks import statements as statements_mod
from estavo_hooks import licence as licence_mod
from estavo_hooks import platform_settings as ps_mod
from estavo_hooks import wallet as wallet_mod
from estate_ops.licensing import billing
from estavo_hooks.config import ENVIRONMENTS, Config, key_kind, load_tenants
from estavo_hooks.ledger import Ledger, dumps
from estavo_hooks.paystack import Paystack, PaystackError, signature_ok
from estavo_hooks.netavo import Netavo
from estavo_hooks.whatsapp import WhatsApp

log = logging.getLogger("estavo_hooks")
PREFIX = re.compile(r"^([A-Z]{3,4})-")
# One webhook path per Paystack environment, each verified with its own key only (spec 6, phase 3b). The phase 3 path
# /paystack/webhook is retired: it gets the 404 like any other path.
WEBHOOK_PATHS = {"/paystack/webhook/test": "test", "/paystack/webhook/live": "live"}
SELF_TEST_PREFIX = "SELFTEST-"
SPLIT_SKIPPED = "split skipped (no subaccount, test)"  # test payments while Paystack KYC is pending (spec 6, phase 3b)  # matches no tenant prefix (3-4 letters), so a self-test can never be routed
FORWARD_PATH = "/api/method/estate_ops.payments.hooks_client.event"
MAX_BODY = 256 * 1024


def not_found():
	return Response("Not Found", status=404, content_type="text/plain")


def prefix_of(reference: str) -> str | None:
	m = PREFIX.match(reference or "")
	return m.group(1) if m else None


def sign_for_site(token: str, body: bytes, ts: int | None = None, env: str = "test") -> tuple:
	"""The forward to a site is signed over timestamp, environment and body, so the environment cannot be changed in transit."""
	ts = int(time.time() if ts is None else ts)
	return str(ts), hmac.new(token.encode(), f"{ts}.{env}.".encode() + body, hashlib.sha256).hexdigest()


CONSOLE = object()  # the principal of the Master console's credential (never a tenant)


class Hooks:
	def __init__(self, cfg: Config, ledger: Ledger | None = None, paystack=None, http=None, today=None):
		self.cfg = cfg
		cfg.data_dir.mkdir(parents=True, exist_ok=True)
		self.ledger = ledger or Ledger(cfg.data_dir / "ledger.sqlite")
		# one Paystack client per environment, each with only its own key (tests may pass one client for both, or a dict)
		if isinstance(paystack, dict):
			self.clients = paystack
		else:
			self.clients = {env: paystack or Paystack(lambda env=env: cfg.paystack_key(env), cfg.paystack_base) for env in ENVIRONMENTS}
		self.http = http or requests.Session()
		self.today = today  # tests pin the date
		self._tenants, self._loaded = {}, 0.0
		self.whatsapp = WhatsApp(self)
		self.netavo = Netavo(self)

	# -- tenants --------------------------------------------------------------------------------------------------
	def tenants(self) -> dict:
		if time.time() - self._loaded > 30:  # the registry is re-read every 30 s
			self._tenants, self._loaded = load_tenants(self.cfg), time.time()
		return self._tenants

	def env_of(self, tenant) -> str:
		return self.cfg.tenant_environment(tenant)

	def client(self, env: str) -> Paystack:
		"""The Paystack client of that environment; refused when its key is missing or of the other environment's kind."""
		status = self.cfg.key_status(env)
		if status == "none":
			raise ApiError(f"no Paystack {env} key is installed in estavo-hooks", 503)
		if status == "mismatch":
			raise ApiError(f"the Paystack {env} key file holds a key of the other environment: refused", 503)
		return self.clients[env]

	def tenant_by_site(self, site: str):
		return next((t for t in self.tenants().values() if t["site_name"] == site), None)

	def licence(self, tenant):
		return licence_mod.current(self.cfg, tenant, self.today() if callable(self.today) else self.today)

	# -- client address -------------------------------------------------------------------------------------------
	def client_ip(self, request: Request) -> str:
		"""The address a webhook is judged by (spec 4.1, decision 4).
		- Not from NPM: the connecting address itself.
		- From NPM: CF-Connecting-IP. The webcontrol VPS firewall admits only Cloudflare's ranges to NPM, so every request
		  NPM forwards came through Cloudflare, which sets this header. Without it the answer is NPM's own address, never
		  a Paystack IP, so a 404."""
		remote = request.remote_addr or ""
		if not self._in(remote, self.cfg.trusted_proxies):
			return remote
		return request.headers.get("CF-Connecting-IP", "").strip() or remote

	@staticmethod
	def _in(addr: str, networks) -> bool:
		try:
			ip = ipaddress.ip_address(addr)
		except ValueError:
			return False
		return any(ip in ipaddress.ip_network(p, strict=False) for p in networks)

	# == public listener ==========================================================================================
	def public_app(self, environ, start_response):
		request = Request(environ)
		if request.path == "/whatsapp/webhook" and request.method in ("GET", "POST"):
			return self.whatsapp.handle(request)(environ, start_response)
		if request.path.startswith("/netavo/webhook/") and request.method == "POST":
			return self.netavo.handle(request, request.path[len("/netavo/webhook/"):])(environ, start_response)
		if request.path not in WEBHOOK_PATHS or request.method != "POST":
			return not_found()(environ, start_response)
		return self.paystack_webhook(request, WEBHOOK_PATHS[request.path])(environ, start_response)

	def paystack_webhook(self, request: Request, path_env: str = "test") -> Response:
		ip = self.client_ip(request)
		from_paystack = ip in self.cfg.webhook_ips
		# A source that is not Paystack's is read only while a self-test is open (a "Test Paystack" press, at most 2 min);
		# otherwise it gets the 404 at once, as before.
		env = path_env
		open_tests = {} if from_paystack else self.ledger.open_self_tests()
		if not from_paystack and not open_tests:
			self.ledger.add_event(ip=ip, valid=False, reason="source IP not Paystack's", environment=env)
			return not_found()
		if (request.content_length or 0) > MAX_BODY:
			self.ledger.add_event(ip=ip, valid=False, reason="body too large", environment=env)
			return not_found()
		raw = request.get_data(cache=False)
		# verified with this path's key only: a test-signed event on the live path (or the reverse) fails here
		if not signature_ok(raw, request.headers.get("x-paystack-signature", ""), self.cfg.paystack_key(env)):
			self.ledger.add_event(ip=ip, valid=False, reason="bad signature" if from_paystack else "source IP not Paystack's", environment=env)
			return not_found()
		try:
			payload = json.loads(raw)
			data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
		except (ValueError, AttributeError):
			self.ledger.add_event(ip=ip, valid=False, reason="not JSON", environment=env)
			return not_found()
		domain = str(data.get("domain") or "").lower()
		if domain and domain != env:  # Paystack marks each event test or live
			self.ledger.add_event(ip=ip, valid=False, reason=f"a {domain} event on the {env} path", environment=env)
			return not_found()
		event = str(payload.get("event") or "")
		reference = str(data.get("reference") or "")
		meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
		if meta.get("estavo_self_test") or reference.startswith(SELF_TEST_PREFIX):
			return self.self_test_arrived(request, ip, from_paystack, path_env, str(meta.get("estavo_self_test") or ""), event, reference, raw)
		if not from_paystack:
			self.ledger.add_event(ip=ip, valid=False, reason="source IP not Paystack's", environment=env)
			return not_found()
		self.ingest(event, data, raw, env, ip)
		return Response("ok", status=200)

	def ingest(self, event: str, data: dict, raw: bytes, env: str, ip: str):
		"""A verified Paystack event: stored, routed by its reference, its shares and sweep recorded, and forwarded to the site. The one path
		for a webhook and for `paystack-reconcile` re-applying a payment a restore lost, so both do exactly the same."""
		reference = str(data.get("reference") or "")
		tenant, reason = self.route(event, data, env)
		event_id = self.ledger.add_event(ip=ip, valid=True, reason=reason, event=event, reference=reference,
		                                 tenant=tenant["id"] if tenant else "", raw=raw.decode("utf-8", "replace"), environment=env)
		if not tenant:
			log.warning("unrouted Paystack %s event %s (%s): %s", env, event_id, event, reason)
			self.alert_if_mismatch(reason, env, reference, data)
			return  # kept and reported, never dropped (spec 4.1)
		if self.ledger.invoice_attempt(reference):  # a renewal or maintenance invoice paid on Paystack: Flexsource's own money too
			if event == "charge.success":
				self.confirm_invoice_payment(tenant, env, data)
			return
		if self.ledger.topup(reference):  # Flexsource's own money: credited here, not an estate's payment, so no share and no forward
			if event == "charge.success":
				self.confirm_topup(tenant, env, data)
			return
		if event == "charge.success":
			self.ledger.record_shares(tenant["id"], data, env)
			self.confirm_sweep(tenant, env, data)
		elif event == "charge.failed":
			self.cancel_sweep(tenant, env, reference)
		self.forward(event_id, tenant, raw, env)

	# -- after a restore: payments Paystack has and this ledger does not (runbook section 6) -------------------------------------------
	def reconcile(self, tenant_id: str, since: str, apply: bool = False, until: str = "", env: str | None = None) -> dict:
		"""Successful Paystack payments since `since` that belong to this tenant and that no stored event records. Without `apply` it only
		lists them; with it each goes through `ingest` as the event Paystack would have sent. Safe to repeat: once an event is stored the
		payment is no longer missing. A payment that is Flexsource's own money (a top-up or an invoice) is listed but needs a person: the
		request that started it lives in the ledger a restore may have lost."""
		tenant = next((t for t in self.tenants().values() if t["id"] == tenant_id), None)
		if not tenant:
			raise ApiError("no such tenant", 404)
		env = env or self.env_of(tenant)
		client = self.client(env)
		missing, seen, page = [], 0, 1
		while True:
			rows = client.transactions(since, until, page=page)
			for txn in rows:
				seen += 1
				reference = str(txn.get("reference") or "")
				owner, _why = self.route("charge.success", txn, env)
				if not owner or owner["id"] != tenant["id"]:
					continue
				if self.ledger.query("select 1 from events where valid = 1 and event = 'charge.success' and reference = ? and environment = ? limit 1", (reference, env)):
					continue
				missing.append(txn)
			if len(rows) < 100:
				break
			page += 1
		out = {"tenant": tenant["id"], "environment": env, "since": since, "paystack_successful": seen,
		       "missing": [{"reference": t.get("reference"), "amount": billing.to_naira(int(t.get("amount") or 0)), "paid_at": t.get("paid_at")} for t in missing],
		       "applied": []}
		if apply:
			for txn in missing:
				raw = json.dumps({"event": "charge.success", "data": txn}, separators=(",", ":")).encode()
				self.ingest("charge.success", txn, raw, env, "reconcile")
				out["applied"].append(txn.get("reference"))
		return out

	def self_test_arrived(self, request, ip, from_paystack, path_env, nonce, event, reference, raw) -> Response:
		"""A signed self-test reached the public listener: record each check, and stop. Never routed, never forwarded."""
		test = self.ledger.open_self_tests().get(nonce) if nonce else None
		if not test:  # not ours, expired or already used: the same 404 as any other refused event
			self.ledger.add_event(ip=ip, valid=False, reason="self-test without an open nonce", environment=path_env)
			return not_found()
		remote = request.remote_addr or ""
		via_npm = self._in(remote, self.cfg.trusted_proxies) and bool(request.headers.get("CF-Connecting-IP", "").strip())
		paystack_ips = ", ".join(self.cfg.webhook_ips)
		checks = [
			check("path", via_npm, "Arrived through Cloudflare and NPM (from NPM's address, with Cloudflare's client-address header)."
			      if via_npm else f"Did not arrive through NPM: the connection came from {remote or 'an unknown address'}."),
			check("ip", True, (f"Source {ip} is one of Paystack's addresses." if from_paystack else
			      f"IP check ran: the source was {ip}, which is not one of Paystack's addresses ({paystack_ips}), so a real event "
			      "from there would be refused. This self-test was let through only because it carried a valid one-time code.")),
			check("signature", True, f"Signature verified with the {path_env} secret key."),
			check("environment", path_env == test["environment"],
			      f"Sent to the {path_env} webhook path for a tenant on {test['environment']}."
			      + ("" if path_env == test["environment"] else " They must match.")),
			check("not posted", True, "Recorded as a self-test only: not routed to any estate and not forwarded, so nothing was posted."),
		]
		if not self.ledger.add_self_test_result(nonce, {"source_ip": ip, "checks": checks}):
			self.ledger.add_event(ip=ip, valid=False, reason="self-test nonce used twice", environment=path_env)
			return not_found()
		self.ledger.add_event(ip=ip, valid=True, reason="self-test", event=event, reference=reference, tenant="",
		                      raw=raw.decode("utf-8", "replace"), environment=path_env)
		return Response("ok", status=200)

	def route(self, event: str, data: dict, env: str = "test"):
		"""(tenant, reason): by our reference prefix, else by DVA account number or customer code, all within the event's
		environment. A tenant on the other environment never receives it ("environment mismatch": kept, not forwarded)."""
		tenants = self.tenants()
		code = prefix_of(str(data.get("reference") or ""))
		if code:
			t = tenants.get(code)
			if not t:
				return None, f"unknown prefix {code}"
			if self.env_of(t) != env:
				return None, f"environment mismatch: a {env} event for {t['id']}, which is on {self.env_of(t)}"
			if not self._subaccount_matches(t, data, env):
				return None, f"subaccount does not match tenant {t['id']}"
			return t, "prefix"
		for number in self._dva_numbers(data):
			row = self.ledger.dva(number, env)
			if row and row["tenant"] in {t["id"] for t in tenants.values()}:
				t = next(t for t in tenants.values() if t["id"] == row["tenant"])
				if self.env_of(t) != env:
					return None, f"environment mismatch: a {env} event for {t['id']}, which is on {self.env_of(t)}"
				if not self._subaccount_matches(t, data, env):
					return None, f"subaccount does not match tenant {t['id']}"
				return t, "dva"
		cust = data.get("customer") if isinstance(data.get("customer"), dict) else {}
		if cust.get("customer_code"):
			row = self.ledger.dva_by_customer(cust["customer_code"], env)
			if row:
				t = next((t for t in tenants.values() if t["id"] == row["tenant"]), None)
				if t and self.env_of(t) == env and self._subaccount_matches(t, data, env):
					return t, "dva customer"
		return None, "no prefix and no known DVA"

	MISMATCH_REASONS = ("subaccount does not match", "environment mismatch")

	def alert_if_mismatch(self, reason: str, env: str, reference: str, data: dict, tenant_id: str = ""):
		"""A payment whose split or environment does not belong to its tenant: an alert for the Master (spec 9.5). Kept in the
		ledger and shown by `cli alerts` and the platform digest; also a WARNING in the log."""
		if not any(reason.startswith(r) for r in self.MISMATCH_REASONS):
			return
		code = prefix_of(reference or "")
		tenant = next((t for t in self.tenants().values() if t["short_code"] == code), None)
		sub = (data.get("subaccount") or {}).get("subaccount_code") if isinstance(data.get("subaccount"), dict) else None
		self.ledger.add_alert("payment mismatch", tenant_id or (tenant["id"] if tenant else ""), env, reference or "",
		                      f"{reason} (event subaccount: {sub or 'none'}; amount {data.get('amount')})")
		log.warning("PAYMENT ALERT %s %s: %s", env, reference, reason)

	def _subaccount_matches(self, tenant, data, env: str | None = None) -> bool:
		sub = data.get("subaccount") if isinstance(data.get("subaccount"), dict) else {}
		codes = {sub.get("subaccount_code")} if sub.get("subaccount_code") else set()
		group = (data.get("split") or {}).get("shares") if isinstance(data.get("split"), dict) else None
		if isinstance(group, dict):  # a per-payment split group (the sweep) names its subaccounts in its shares
			codes |= {s.get("subaccount_code") for s in group.get("subaccounts") or [] if s.get("subaccount_code")}
		if not codes:
			return True  # events without a split (refunds, transfers) carry none
		rent = self.ledger.rent_payment(str(data.get("reference") or ""))
		if rent:  # a rent payment was started with ITS building's payee subaccount (recorded then): only that one is right for it
			return rent["tenant"] == tenant["id"] and rent["environment"] == (env or self.env_of(tenant)) and codes == {rent["code"]}
		mine = self.ledger.subaccount(tenant["id"], env or self.env_of(tenant))
		return bool(mine) and codes == {mine["code"]}

	@staticmethod
	def _dva_numbers(data: dict) -> list:
		out = []
		auth = data.get("authorization") if isinstance(data.get("authorization"), dict) else {}
		for v in (auth.get("receiver_bank_account_number"), (data.get("metadata") or {}).get("receiver_account_number")
		          if isinstance(data.get("metadata"), dict) else None, (data.get("dedicated_account") or {}).get("account_number")
		          if isinstance(data.get("dedicated_account"), dict) else None):
			if v:
				out.append(str(v))
		return out

	def forward(self, event_id: int, tenant: dict, raw: bytes, env: str = "test") -> bool:
		token = self.cfg.site_token(tenant["site_name"])
		if not token:
			self.ledger.mark_forwarded(event_id, False, "no site credential")
			return False
		ts, sig = sign_for_site(token, raw, env=env)
		try:
			r = self.http.post(self.cfg.frontend + FORWARD_PATH, data=raw, timeout=20,
			                   headers={"Host": tenant["site_name"], "Content-Type": "application/json", "X-Estavo-Environment": env,
			                            "X-Estavo-Timestamp": ts, "X-Estavo-Signature": sig, "X-Estavo-Event": str(event_id)})
			ok = r.status_code == 200
			self.ledger.mark_forwarded(event_id, ok, "" if ok else f"HTTP {r.status_code}")
			return ok
		except requests.RequestException as e:
			self.ledger.mark_forwarded(event_id, False, type(e).__name__)
			return False

	def retry_forwards(self) -> int:
		sent = 0
		tenants = {t["id"]: t for t in self.tenants().values()}
		for ev in self.ledger.pending_forwards():
			t = tenants.get(ev["tenant"])
			if t and self.forward(ev["id"], t, ev["raw"].encode(), ev.get("environment") or "test"):
				sent += 1
		return sent

	# == internal listener ========================================================================================
	URLS = Map([
		Rule("/v1/initialize", endpoint="initialize", methods=["POST"]),
		Rule("/v1/transfer", endpoint="transfer", methods=["POST"]),
		Rule("/v1/wallet", endpoint="wallet", methods=["GET"]),
		Rule("/v1/topup/quote", endpoint="topup_quote", methods=["POST"]),
		Rule("/v1/topup", endpoint="topup", methods=["POST"]),
		Rule("/v1/topup/verify/<reference>", endpoint="topup_verify", methods=["GET"]),
		Rule("/v1/statements", endpoint="statements", methods=["GET"]),
		Rule("/v1/statements/<period>/<doc>", endpoint="statement_doc", methods=["GET"]),
		Rule("/v1/invoices", endpoint="invoices", methods=["GET"]),
		Rule("/v1/invoices/<number>", endpoint="invoice_doc", methods=["GET"]),
		Rule("/v1/invoices/<number>/pay", endpoint="invoice_pay", methods=["POST"]),
		Rule("/v1/invoice-pay/verify/<reference>", endpoint="invoice_pay_verify", methods=["GET"]),
		Rule("/v1/receipts", endpoint="receipts", methods=["GET"]),
		Rule("/v1/receipts/<number>", endpoint="receipt_doc", methods=["GET"]),
		Rule("/v1/units", endpoint="units", methods=["POST"]),
		Rule("/v1/verify/<reference>", endpoint="verify", methods=["GET"]),
		Rule("/v1/refund", endpoint="refund", methods=["POST"]),
		Rule("/v1/dva", endpoint="dva", methods=["POST"]),
		Rule("/v1/banks", endpoint="banks", methods=["GET"]),
		Rule("/v1/payee/lookup", endpoint="payee_lookup", methods=["POST"]),
		Rule("/v1/payee", endpoint="payee_save", methods=["POST"]),
		Rule("/v1/payee/<path:building>", endpoint="payee", methods=["GET"]),
		Rule("/v1/status", endpoint="status", methods=["GET"]),
		Rule("/v1/statement", endpoint="statement", methods=["GET"]),
		Rule("/v1/selftest", endpoint="selftest", methods=["POST"]),
		Rule("/v1/console/clients", endpoint="console_clients", methods=["GET"]),
		Rule("/v1/console/platform", endpoint="console_platform", methods=["GET"]),
		Rule("/v1/console/c/<tid>", endpoint="console_client", methods=["GET"]),
		Rule("/v1/console/c/<tid>/statements/<period>/<doc>", endpoint="console_statement_doc", methods=["GET"]),
		Rule("/v1/console/c/<tid>/invoices/<number>", endpoint="console_invoice_doc", methods=["GET"]),
		Rule("/v1/console/c/<tid>/receipts/<number>", endpoint="console_receipt_doc", methods=["GET"]),
		Rule("/health", endpoint="health", methods=["GET"]),
	])

	def internal_app(self, environ, start_response):
		request = Request(environ)
		try:
			endpoint, args = self.URLS.bind_to_environ(environ).match()
		except HTTPException:
			return not_found()(environ, start_response)
		if endpoint == "health":
			return self.json({"ok": True, "keys": self.cfg.key_statuses()})(environ, start_response)
		tenant = self.authenticate(request)
		if not tenant:
			return self.json({"error": "unauthorised"}, 401)(environ, start_response)
		if (tenant is CONSOLE) != endpoint.startswith("console_"):  # the console reaches only console_*, a tenant never does
			return self.json({"error": "unauthorised"}, 401)(environ, start_response)
		try:
			body = request.get_json(silent=True) or {}
			resp = getattr(self, "api_" + endpoint)(tenant, body, **args)
		except ApiError as e:
			resp = self.json({"error": str(e)}, e.status)
		except PaystackError as e:
			resp = self.json({"error": f"Paystack: {e}"}, 502)
		return resp(environ, start_response)

	def authenticate(self, request: Request):
		site = request.headers.get("X-Estavo-Site", "")
		given = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
		expected = self.cfg.site_token(site)
		if not expected or not given or not hmac.compare_digest(expected, given):
			return None
		if site == self.cfg.console_site:
			return CONSOLE
		return self.tenant_by_site(site)

	@staticmethod
	def json(obj, status=200) -> Response:
		return Response(dumps(obj), status=status, content_type="application/json")

	def own_reference(self, tenant, reference: str) -> str:
		if prefix_of(reference) != tenant["short_code"]:
			raise ApiError(f"reference is outside {tenant['short_code']}-", 403)
		return reference

	def no_subaccount_allowed(self, tenant) -> bool:
		"""While Paystack KYC is pending (spec 6, phase 3b): test payments on the main account only, no split. Only with the
		Master's per-tenant flag, on a staging tenant, on test (tenant and key), and only while it has no subaccount."""
		return bool((tenant.get("payments") or {}).get("allow_no_subaccount") is True and tenant.get("staging") is True
		            and self.env_of(tenant) == "test" and self.cfg.key_status("test") == "ok"
		            and not self.ledger.subaccount(tenant["id"], "test"))

	ACCOUNT_ENV = {"sandbox": "test", "test": "test", "live": "live"}

	def check_account_environment(self, tenant, body):
		"""The site's gateway account must be on the tenant's environment (sandbox = test): a live account on a test tenant,
		or a sandbox account on a live one, is refused."""
		given = body.get("account_environment")
		if given is None:
			return
		env = self.env_of(tenant)
		if self.ACCOUNT_ENV.get(str(given)) != env:
			raise ApiError(f"this estate is on Paystack {env}, but the site's gateway account is {given}: refused", 409)

	def collection(self, tenant, own_subaccount: bool = True) -> dict:
		"""Why this tenant may not start a payment now, or the subaccount to start it with (in the tenant's environment). A rent payment goes to its building's payee,
		not the estate's own subaccount (`own_subaccount=False`: the licence and key checks apply, the estate's own subaccount is not needed)."""
		st = self.licence(tenant)
		if not st.payments_open:
			raise ApiError("payments are closed for this estate's licence", 409)
		env = self.env_of(tenant)
		self.client(env)  # its key must be installed and of the right kind
		if not own_subaccount:
			return {"subaccount": None, "method": st.method or "company"}
		sub = self.ledger.subaccount(tenant["id"], env)
		if not sub and self.no_subaccount_allowed(tenant):
			return {"subaccount": None, "method": st.method or "company"}
		if not sub:
			raise ApiError("this estate has no Paystack subaccount yet", 409)
		if sub["status"] == "disabled":  # never falls back to a charge without a split: a disabled split stops collections
			raise ApiError("this estate's payment split is disabled", 409)
		if env == "live" and not sub["verified"]:
			raise ApiError("subaccount awaiting verification", 409)
		return {"subaccount": sub["code"], "method": st.method or "company"}

	# -- the sweep (licence wallet spec section 5): Flexsource's capped share of an online payment, taken by a split group ----
	def plan_sweep(self, tenant, env, amount: int, body, subaccount) -> int:
		"""Flexsource's share in kobo: 0 unless the client is on the Flow plan and pays into a subaccount."""
		found = licence_mod.payload(self.cfg, tenant) or {}
		if found.get("plan") != "flow" or not subaccount:
			return 0
		rent = body.get("rent_kobo")
		units = self.ledger.unit_report(tenant["id"], env)
		terms = ps_mod.gross_terms(found["terms"], ps_mod.vat_for(self.ledger, ps_mod.this_month()))  # the target includes the VAT it will be debited
		return billing.sweep_share_kobo("flow", terms, amount, self.ledger.wallet_balance(tenant["id"], env),
		                                self.ledger.sweeps_pending_total(tenant["id"], env), units["peak"] if units else None,
		                                int(rent) if rent not in (None, "") else None)

	def make_sweep_group(self, tenant, env, ref: str, amount: int, share: int, subaccount: str):
		"""The per-payment split group: the client's amount to its subaccount, the remainder (the sweep share, and nothing else) to the
		main account, Paystack's fee shared in proportion. If Paystack refuses, the payment goes ahead with no sweep and the Master
		is alerted: a resident's payment is never held back over Flexsource's fee."""
		if not 0 < share < amount:
			return None
		try:
			data = self.client(env).create_split(name=f"{tenant['id']} {ref}"[:100], type="flat", currency="NGN", bearer_type="all-proportional",
			                                     subaccounts=[{"subaccount": subaccount, "share": amount - share}])
			code = data.get("split_code")
			if not code:
				raise PaystackError("no split code in the answer")
		except PaystackError as e:
			self.ledger.add_alert("sweep skipped", tenant["id"], env, ref, f"the split group was refused ({e}); the payment went ahead without a sweep")
			log.warning("SWEEP SKIPPED %s: %s", ref, e)
			return None
		self.ledger.add_sweep(ref, tenant["id"], env, share, amount, code, data.get("id"))
		return code

	def _deactivate_group(self, row):
		try:
			self.client(row["environment"]).deactivate_split(row["split_id"], f"{row['client']} {row['reference']} (closed)"[:100])
		except Exception:  # a group left active is harmless: it is used once
			log.warning("could not deactivate split group %s", row.get("split_code"))

	def confirm_sweep(self, tenant, env, data: dict):
		"""A payment with a sweep succeeded: credit what Flexsource actually received (its share after its part of Paystack's fee), once."""
		ref = str(data.get("reference") or "")
		row = self.ledger.sweep(ref) if ref else None
		if not row or row["client"] != tenant["id"] or row["environment"] != env or row["state"]:
			return
		group = data.get("split") if isinstance(data.get("split"), dict) else {}
		if group.get("split_code") and group["split_code"] != row["split_code"]:
			self.ledger.add_alert("payment mismatch", tenant["id"], env, ref, "the paid split group is not the one issued for this payment")
			return
		net = int((group.get("shares") or {}).get("integration") or row["amount"])
		self.ledger.add_wallet_entry(tenant["id"], env, "credit", "sweep", net, ref, "sweep from an online payment", "")  # once per reference
		self.ledger.sweep_outcome(ref, "confirmed", net)
		self._deactivate_group(row)

	def cancel_sweep(self, tenant, env, reference: str):
		row = self.ledger.sweep(reference) if reference else None
		if row and row["client"] == tenant["id"] and row["environment"] == env and not row["state"] and self.ledger.sweep_outcome(reference, "cancelled"):
			self._deactivate_group(row)

	def cancel_stale_sweeps(self) -> int:
		"""Payments that never completed: ask Paystack once (a missed webhook must not lose a credit), then cancel."""
		done = 0
		by_id = {t["id"]: t for t in self.tenants().values()}
		for row in self.ledger.stale_sweeps():
			tenant = by_id.get(row["client"])
			if not tenant:
				continue
			try:
				data = self.client(row["environment"]).verify(row["reference"])
			except Exception:
				continue  # ask again next time
			if str(data.get("status")).lower() == "success":
				self.ledger.record_shares(tenant["id"], data, row["environment"])
				self.confirm_sweep(tenant, row["environment"], data)
			else:
				self.cancel_sweep(tenant, row["environment"], row["reference"])
			done += 1
		return done

	def _payment_request(self, tenant, body):
		"""What a card checkout and a transfer have in common: our reference, the environment checks, the licence, the split
		(or its absence while KYC is pending) and the metadata. Returns (reference, Paystack request, collection, split note, fee)."""
		ref = self.own_reference(tenant, str(body.get("reference") or ""))
		if body.get("account_environment") is None:
			raise ApiError("the site must say which environment its gateway account is on", 400)
		self.check_account_environment(tenant, body)
		amount = int(body.get("amount_kobo") or 0)
		fee = int(body.get("flexsource_fee_kobo") or 0)
		if amount <= 0 or fee < 0 or fee >= amount:
			raise ApiError("bad amount", 400)
		building = " ".join(str(body.get("payee_building") or "").split())
		c = self.collection(tenant, own_subaccount=not building)
		payee = None
		if building:
			# RENT: the money goes to the building's payee (set by staff, approved by the President, held here), never to the estate's own subaccount. The site names
			# the building only; the subaccount code comes from this ledger, so no site can name an account of its own choosing.
			env = self.env_of(tenant)
			payee = self.ledger.building_payee(tenant["id"], building, env)
			if not payee or payee["status"] != "active":
				raise ApiError("this building has no payee yet: rent cannot be paid online until one is set", 409)
			if env == "live" and not payee["verified"]:
				raise ApiError("the building's payee account is awaiting verification", 409)
			c = {**c, "subaccount": payee["code"]}
		if fee:
			# Flexsource's share of a client's payment is worked out by estavo-hooks from the signed licence (the sweep, spec
			# licence wallet section 5), never named by a site: no request can send a client's money to the main account (23 Dec)
			raise ApiError("a payment's Flexsource share is set by estavo-hooks, not by a site", 400)
		request = {"email": str(body.get("email") or ""), "amount": amount, "reference": ref, "currency": "NGN",
		           "subaccount": c["subaccount"], "transaction_charge": fee, "bearer": "subaccount",
		           "metadata": {**(body.get("metadata") or {}), "tenant": tenant["id"]}}
		split_note = None
		if c["subaccount"] is None:  # KYC pending, staging, test only (no_subaccount_allowed): the main account takes it all
			for k in ("subaccount", "transaction_charge", "bearer"):
				request.pop(k)
			split_note = SPLIT_SKIPPED
			request["metadata"]["estavo_split"] = "skipped"
		request["metadata"]["estavo_environment"] = self.env_of(tenant)
		if payee:
			request["metadata"]["estavo_payee_building"] = building
			self.ledger.add_rent_payment(ref, tenant["id"], self.env_of(tenant), building, payee["code"])
		sweep = 0
		share = self.plan_sweep(tenant, self.env_of(tenant), amount, body, c["subaccount"])
		if share:
			code = self.make_sweep_group(tenant, self.env_of(tenant), ref, amount, share, c["subaccount"])
			if code:
				for k in ("subaccount", "transaction_charge", "bearer"):
					request.pop(k, None)
				request["split_code"] = code
				request["metadata"]["estavo_sweep_kobo"] = share
				sweep = share
		return ref, request, c, split_note, fee, sweep

	def api_initialize(self, tenant, body):
		"""A card payment on Paystack's hosted checkout (the site asks for channels ["card"]; bank transfer is /v1/transfer)."""
		ref, request, c, split_note, fee, sweep = self._payment_request(tenant, body)
		if body.get("callback_url"):
			request["callback_url"] = str(body["callback_url"])
		if body.get("channels"):
			request["channels"] = [ch for ch in body["channels"] if ch in ("card", "bank", "ussd", "bank_transfer", "qr")]
		data = self.client(self.env_of(tenant)).initialize(**request)
		return self.json({"authorization_url": data.get("authorization_url"), "access_code": data.get("access_code"),
		                  "reference": data.get("reference") or ref, "subaccount": c["subaccount"],
		                  "transaction_charge": fee if c["subaccount"] else 0, "split_note": split_note, "sweep_kobo": sweep})

	def api_transfer(self, tenant, body):
		"""Pay with Transfer (spec section 6, phase 3c): Paystack's Charge API with `bank_transfer` answers with a one-time
		account for this payment, which the site shows on its own page. Same checks and split as the card checkout."""
		ref, request, c, split_note, fee, sweep = self._payment_request(tenant, body)
		expires = str(body.get("expires_at") or "")
		request["bank_transfer"] = {"account_expires_at": expires} if expires else {}
		data = self.client(self.env_of(tenant)).charge(**request)
		bank = data.get("bank") if isinstance(data.get("bank"), dict) else {}
		number = str(data.get("account_number") or "")
		if not number:
			raise ApiError(f"Paystack gave no transfer account ({data.get('status') or 'no status'}: {data.get('display_text') or 'no reason'})", 502)
		return self.json({"reference": data.get("reference") or ref, "account_number": number, "account_name": data.get("account_name") or "",
		                  "bank": bank.get("name") or str(data.get("bank") or ""), "expires_at": data.get("account_expires_at"),
		                  "status": data.get("status"), "subaccount": c["subaccount"],
		                  "transaction_charge": fee if c["subaccount"] else 0, "split_note": split_note, "sweep_kobo": sweep})

	def api_verify(self, tenant, body, reference):
		ref = self.own_reference(tenant, reference)
		env = self.env_of(tenant)
		data = self.client(env).verify(ref)
		domain = str(data.get("domain") or "").lower()
		if domain and domain != env:
			raise ApiError(f"a {domain} transaction for an estate on {env}: refused", 409)
		if not self._subaccount_matches(tenant, data, env):
			self.alert_if_mismatch("subaccount does not match", env, ref, data, tenant["id"])
			raise ApiError("the transaction belongs to another subaccount", 409)
		share = self.ledger.record_shares(tenant["id"], data, env) if str(data.get("status")).lower() == "success" else None
		if share:
			self.confirm_sweep(tenant, env, data)
		keep = ("id", "status", "reference", "amount", "currency", "paid_at", "channel", "gateway_response", "fees",
		        "fees_split", "customer", "authorization", "metadata", "requested_amount")
		return self.json({"data": {k: data.get(k) for k in keep if k in data}, "share": share})

	def api_refund(self, tenant, body):
		ref = self.own_reference(tenant, str(body.get("reference") or ""))
		amount = int(body.get("amount_kobo") or 0) or None
		env = self.env_of(tenant)
		data = self.client(env).refund(ref, amount, str(body.get("note") or ""))
		self.ledger.add_refund(tenant["id"], ref, amount, str(data.get("status") or ""), str(body.get("by") or ""), environment=env)
		return self.json({"status": data.get("status"), "id": data.get("id")})

	# -- the payee of a rental building (rentals R1b): the site asks, estavo-hooks holds the Paystack key and the record -------------------
	BANKS_TTL = 12 * 3600

	@staticmethod
	def _holder(name) -> str:
		return " ".join(re.sub(r"[^\w\s]", " ", str(name or "")).upper().split())

	@staticmethod
	def _masked(number) -> str:
		n = str(number or "")
		return "******" + n[-4:] if len(n) >= 4 else "****"

	def _payee_view(self, row) -> dict | None:
		if not row:
			return None
		return {"bank_code": row["bank_code"], "account_name": row["account_name"], "account": self._masked(row["account_number"]), "status": row["status"],
		        "verified": bool(row["verified"]), "since": row["at"], "by": row["by"]}

	def api_banks(self, tenant, body):
		env = self.env_of(tenant)
		cached = getattr(self, "_banks", {}).get(env)
		if not cached or time.time() - cached[0] > self.BANKS_TTL:
			rows = self.client(env).banks()
			self._banks = {**getattr(self, "_banks", {}), env: (time.time(), [{"name": b.get("name"), "code": str(b.get("code"))} for b in rows if b.get("code") and b.get("name")])}
			cached = self._banks[env]
		return self.json({"banks": cached[1]})

	def _bank_account(self, body) -> tuple:
		bank, number = str(body.get("bank_code") or "").strip(), str(body.get("account_number") or "").strip()
		if not re.fullmatch(r"\d{3,6}", bank) or not re.fullmatch(r"\d{10}", number):
			raise ApiError("a bank from the list and a 10-digit account number are needed", 400)
		return bank, number

	def api_payee_lookup(self, tenant, body):
		"""Who holds this account, according to the bank. Creates nothing."""
		bank, number = self._bank_account(body)
		try:
			holder = str(self.client(self.env_of(tenant)).resolve_account(number, bank).get("account_name") or "")
		except PaystackError as e:
			raise ApiError(f"the bank account could not be verified ({e})", 422) from None
		if not holder:
			raise ApiError("the bank gave no account name for that number", 422)
		return self.json({"account_name": holder, "account": self._masked(number)})

	def api_payee_save(self, tenant, body):
		"""Make (or change) a building's payee. The staff member has seen the bank's account name and typed it back to confirm; a change needs a reason
		and makes a NEW subaccount, so payments already started keep the one they began with and only later payments use the new account."""
		building = " ".join(str(body.get("building") or "").split())
		if not 1 <= len(building) <= 140:
			raise ApiError("which building?", 400)
		bank, number = self._bank_account(body)
		reason, by = " ".join(str(body.get("reason") or "").split())[:200], str(body.get("by") or "")[:140]
		env = self.env_of(tenant)
		paystack = self.client(env)
		try:
			holder = str(paystack.resolve_account(number, bank).get("account_name") or "")
		except PaystackError as e:
			raise ApiError(f"the bank account could not be verified ({e})", 422) from None
		if not holder:
			raise ApiError("the bank gave no account name for that number", 422)
		if self._holder(body.get("confirmed_name")) != self._holder(holder):
			raise ApiError(f"the name you confirmed is not the one the bank holds for that account ({holder})", 409)
		cur = self.ledger.building_payee(tenant["id"], building, env)
		if cur and cur["bank_code"] == bank and cur["account_number"] == number and cur["status"] == "active":
			raise ApiError("that account is already this building's payee", 409)
		if cur and len(reason) < 3:
			raise ApiError("a change of payee needs a reason", 400)
		data = paystack.create_subaccount(" ".join(str(body.get("business_name") or building).split())[:100], bank, number, percentage_charge=0,
		                                   description=f"ESTAVO {tenant['id']} building", metadata=json.dumps({"tenant": tenant["id"], "building": building}))
		self.ledger.add_building_payee(tenant["id"], building, env, data["subaccount_code"], bool(data.get("is_verified")), bank, number, holder,
		                               reason or f"set; the bank confirmed the account name: {holder}", by)
		return self.json({"payee": self._payee_view(self.ledger.building_payee(tenant["id"], building, env)), "environment": env, "changed": bool(cur)})

	def api_payee(self, tenant, body, building):
		env = self.env_of(tenant)
		hist = self.ledger.building_payee_history(tenant["id"], building, env)
		return self.json({"payee": self._payee_view(self.ledger.building_payee(tenant["id"], building, env)), "environment": env,
		                  "history": [{"at": h["at"], "by": h["by"], "bank_code": h["bank_code"], "account_name": h["account_name"],
		                               "account": self._masked(h["account_number"]), "reason": h["reason"]} for h in hist]})

	def api_dva(self, tenant, body):
		if not self.cfg.dva_enabled:
			raise ApiError("bank transfer by dedicated account is not offered yet", 409)
		c = self.collection(tenant)
		if not c["subaccount"]:
			raise ApiError("a dedicated account needs the estate's Paystack subaccount", 409)
		env = self.env_of(tenant)
		paystack = self.client(env)
		mine = [d for d in self.ledger.dvas_of(tenant["id"], env) if d["customer"] == str(body.get("customer") or "") and d["state"] == "active"]
		if body.get("customer") and mine:  # the customer's current account (after a renewal it may be a new number)
			return self.json({"account_number": mine[-1]["account_number"], "account_name": None, "bank": mine[-1]["bank"]})
		email = str(body.get("email") or "")
		customer = paystack.create_customer(email=email, first_name=body.get("first_name") or "", last_name=body.get("last_name") or "",
		                                         phone=body.get("phone") or "")
		preferred = body.get("preferred_bank") or "wema-bank"
		acct = paystack.dedicated_account(customer=customer.get("customer_code"), preferred_bank=preferred, subaccount=c["subaccount"])
		number = str(acct.get("account_number") or "")
		bank = (acct.get("bank") or {}).get("name") if isinstance(acct.get("bank"), dict) else acct.get("bank")
		self.ledger.add_dva(number, tenant["id"], customer.get("customer_code") or "", str(body.get("customer") or ""), bank or "",
		                    paystack_id=acct.get("id") or "", preferred_bank=preferred, environment=env)
		return self.json({"account_number": number, "account_name": acct.get("account_name"), "bank": bank})

	# -- dedicated accounts follow the licence (open decision 5, Gabriel 19 Dec) ---------------------------------------
	def sync_dvas(self, tenants: dict | None = None) -> dict:
		"""A licence never closes residents' payment (Gabriel, 26 Dec), so no DVA is deactivated any more. An account that an earlier
		version deactivated at the cut-off is assigned again to the same customer and subaccount, as the licence is not closed. Paystack may give a new
		number on re-assignment: the old one is then recorded as replaced and the new one routes from then on (the site
		reads the customer's current account from /v1/dva). Idempotent; every change kept in dva_states."""
		out = {"deactivated": [], "reactivated": [], "replaced": [], "errors": []}
		for t in (tenants if tenants is not None else self.tenants()).values():
			tid = t["id"]
			env = self.env_of(t)
			dvas = self.ledger.dvas_of(tid, env)
			if not dvas:
				continue
			st = self.licence(t)
			for d in dvas:
				num = d["account_number"]
				try:
					if st.payments_open and d["state"] == "deactivated":
						sub = self.ledger.subaccount(tid, env)
						if not sub:
							raise ApiError("no subaccount")
						acct = self.client(env).dedicated_account(customer=d["customer_code"], preferred_bank=d.get("preferred_bank") or "wema-bank",
						                                       subaccount=sub["code"])
						new = str(acct.get("account_number") or "")
						if new and new != num:
							bank = (acct.get("bank") or {}).get("name") if isinstance(acct.get("bank"), dict) else acct.get("bank")
							self.ledger.add_dva(new, tid, d["customer_code"], d["customer"], bank or "", paystack_id=acct.get("id") or "",
							                    preferred_bank=d.get("preferred_bank") or "", environment=env)
							self.ledger.set_dva_state(num, tid, "replaced", f"licence renewed; new account {new}")
							out["replaced"].append([num, new])
						else:
							self.ledger.set_dva_state(num, tid, "active", "licence renewed")
							out["reactivated"].append(num)
				except Exception as e:  # one account's failure never stops the others; tried again next run
					log.warning("DVA %s of %s: %s", num, tid, e)
					out["errors"].append(f"{num}: {type(e).__name__}: {str(e)[:120]}")
		return out

	def api_units(self, tenant, body):
		"""The site reports a month's unit counts (the count on the 1st and the peak) for the 1st's debit and the month-end true-up."""
		period = str(body.get("period") or "")
		if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", period):
			raise ApiError("period must be YYYY-MM", 400)
		try:
			first, peak, licensed = (int(body[k]) for k in ("count_on_first", "peak", "licensed_units"))
		except (KeyError, TypeError, ValueError):
			raise ApiError("count_on_first, peak and licensed_units are whole numbers", 400) from None
		if min(first, peak, licensed) < 0 or peak < first:
			raise ApiError("the counts are not possible (the peak is at least the count on the 1st)", 400)
		self.ledger.add_unit_report(tenant["id"], self.env_of(tenant), period, first, peak, licensed, int(body.get("above_licence_months") or 0))
		return self.json({"ok": True})

	# -- licence credit top-ups (licence wallet spec section 8; Gabriel, 23 Dec: the client bears Paystack's fee unless its licence says
	# otherwise, and the full amount entered is credited). The money is Flexsource's own (a prepayment of its fees), so it goes to the main
	# account with no client subaccount and no split; the one place that is allowed.
	TOPUP_MIN_KOBO, TOPUP_MAX_KOBO = 100_000, 10_000_000_000  # 1,000 to 100,000,000 naira

	def _topup_terms(self, tenant) -> dict:
		found = licence_mod.payload(self.cfg, tenant) or {}
		if not found.get("terms"):
			raise ApiError("this client has no licence credit to top up", 409)
		return found["terms"]

	def api_topup_quote(self, tenant, body):
		terms = self._topup_terms(tenant)
		try:
			net = billing.to_kobo(body.get("amount"))
		except Exception:
			raise ApiError("amount is a number of naira", 400) from None
		if not self.TOPUP_MIN_KOBO <= net <= self.TOPUP_MAX_KOBO:
			raise ApiError("a top-up is between 1,000 and 100,000,000 naira", 400)
		q = billing.topup_quote(billing.to_naira(net), terms.get("topup_fee_bearer", "client"))
		return self.json({k: q[k] for k in ("credited", "fee", "total", "bearer")})

	def api_topup(self, tenant, body):
		"""Start a card top-up: Paystack's hosted checkout for the total, tied to this client by its reference prefix."""
		env = self.env_of(tenant)
		if body.get("account_environment") is None:
			raise ApiError("the site must say which environment its gateway account is on", 400)
		self.check_account_environment(tenant, body)
		ref = str(body.get("reference") or "")
		if prefix_of(ref) != tenant["short_code"] or not ref.startswith(f"{tenant['short_code']}-TOPUP-"):
			raise ApiError(f"a top-up reference is {tenant['short_code']}-TOPUP-...", 403)
		terms = self._topup_terms(tenant)
		try:
			net = billing.to_kobo(body.get("amount"))
		except Exception:
			raise ApiError("amount is a number of naira", 400) from None
		if not self.TOPUP_MIN_KOBO <= net <= self.TOPUP_MAX_KOBO:
			raise ApiError("a top-up is between 1,000 and 100,000,000 naira", 400)
		self.client(env)  # the key must be installed
		bearer = terms.get("topup_fee_bearer", "client")
		q = billing.topup_quote(billing.to_naira(net), bearer)
		request = {"email": str(body.get("email") or ""), "amount": q["gross_kobo"], "reference": ref, "currency": "NGN", "channels": ["card"],
		           "metadata": {"purpose": "licence_topup", "tenant": tenant["id"], "net_kobo": net, "estavo_environment": env}}
		if body.get("callback_url"):
			request["callback_url"] = str(body["callback_url"])
		data = self.client(env).initialize(**request)  # no subaccount, no split: Flexsource's own prepaid fees
		self.ledger.add_topup(ref, tenant["id"], env, net, q["gross_kobo"], bearer)
		return self.json({"authorization_url": data.get("authorization_url"), "reference": data.get("reference") or ref, "credited": q["credited"],
		                  "fee": q["fee"], "total": q["total"]})

	def confirm_topup(self, tenant, env, data: dict) -> dict:
		"""A top-up payment succeeded: credit the amount that was entered, once. A different amount from the one quoted is an alert."""
		ref = str(data.get("reference") or "")
		row = self.ledger.topup(ref)
		if not row or row["client"] != tenant["id"] or row["environment"] != env:
			return {"credited": False, "reason": "unknown top-up"}
		if str(data.get("status")).lower() != "success":
			return {"credited": False, "reason": str(data.get("status"))}
		if int(data.get("amount") or 0) != row["gross"]:
			self.ledger.add_alert("payment mismatch", tenant["id"], env, ref, f"a top-up of {row['gross']} kobo was paid as {data.get('amount')} kobo: not credited")
			return {"credited": False, "reason": "amount mismatch"}
		entry, created = self.ledger.add_wallet_entry(tenant["id"], env, "credit", "topup", row["net"], ref, "online top-up by card", "")
		return {"credited": True, "new": created, "amount": billing.to_naira(entry["amount"])}

	def api_topup_verify(self, tenant, body, reference):
		"""The payer is back from the checkout: ask Paystack now (a missed webhook loses nothing) and credit it."""
		ref = self.own_reference(tenant, reference)
		env = self.env_of(tenant)
		if not self.ledger.topup(ref):
			raise ApiError("not a top-up of this client", 404)
		data = self.client(env).verify(ref)
		out = self.confirm_topup(tenant, env, data)
		return self.json({"status": str(data.get("status")), **out})

	def api_statements(self, tenant, body):
		"""The client's issued monthly statements (newest first) and which of them carry a VAT invoice."""
		rows = self.ledger.statements(tenant["id"], self.env_of(tenant))
		return self.json({"statements": [{"period": r["period"], "issued_at": r["issued_at"], "invoice_number": r["invoice_number"]} for r in rows]})

	def api_statement_doc(self, tenant, body, period, doc):
		"""One issued document as a PDF (`statement` or `invoice`), drawn from the snapshot made when it was issued."""
		import json as _json

		row = self.ledger.statement(tenant["id"], self.env_of(tenant), period)
		if not row or doc not in ("statement", "invoice"):
			raise ApiError("no such statement", 404)
		snap = _json.loads(row["snapshot"])
		if doc == "invoice" and not snap.get("invoice"):
			raise ApiError("that month had no charges, so there is no invoice", 404)
		markup = statements_mod.invoice_html(snap) if doc == "invoice" else statements_mod.statement_html(snap)
		name = f"{row['invoice_number'] if doc == 'invoice' else 'statement-' + period}.pdf"
		return Response(statements_mod.pdf(markup), status=200, content_type="application/pdf",
		                headers={"Content-Disposition": f'inline; filename="{name}"'})

	def api_invoice_pay(self, tenant, body, number):
		"""Start a card or bank-transfer payment of one invoice on Paystack's hosted page. It settles to Flexsource's main account: no
		subaccount, no split. The client pays the invoice's total as it stands; Paystack's fee is Flexsource's."""
		env = self.env_of(tenant)
		if body.get("account_environment") is None:
			raise ApiError("the site must say which environment its gateway account is on", 400)
		self.check_account_environment(tenant, body)
		row = self.ledger.renewal_invoice(tenant["id"], env, number)
		if not row:
			raise ApiError("no such invoice", 404)
		if self.ledger.invoice_payment(number):
			raise ApiError("that invoice is already paid", 409)
		gross = json.loads(row["snapshot"])["invoice"]["gross"]
		ref = f"{tenant['short_code']}-INVPAY-{secrets.token_hex(5).upper()}"
		request = {"email": str(body.get("email") or ""), "amount": gross, "reference": ref, "currency": "NGN", "channels": ["card", "bank_transfer"],
		           "metadata": {"purpose": "licence_invoice", "invoice": number, "tenant": tenant["id"], "estavo_environment": env}}
		if body.get("callback_url"):
			request["callback_url"] = str(body["callback_url"])
		data = self.client(env).initialize(**request)  # no subaccount, no split
		self.ledger.add_invoice_attempt(ref, number, tenant["id"], env, gross)
		return self.json({"authorization_url": data.get("authorization_url"), "reference": data.get("reference") or ref, "total": billing.to_naira(gross)})

	def confirm_invoice_payment(self, tenant, env, data: dict) -> dict:
		"""An invoice payment succeeded: the invoice is paid, its receipt issued and the licence's renewal queued, once. A different amount
		from the invoice's is an alert and settles nothing."""
		ref = str(data.get("reference") or "")
		row = self.ledger.invoice_attempt(ref)
		if not row or row["client"] != tenant["id"] or row["environment"] != env:
			return {"paid": False, "reason": "unknown invoice payment"}
		if str(data.get("status")).lower() != "success":
			return {"paid": False, "reason": str(data.get("status"))}
		if int(data.get("amount") or 0) != row["gross"]:
			self.ledger.add_alert("payment mismatch", tenant["id"], env, ref, f"invoice {row['number']} of {row['gross']} kobo was paid as {data.get('amount')} kobo: not settled")
			return {"paid": False, "reason": "amount mismatch"}
		import datetime as dt

		out = renewals_mod.settle(self.ledger, row["number"], reference=ref, by="paystack", now=dt.datetime.now(statements_mod.LAGOS))
		return {"paid": True, **(out or {})}

	def api_invoice_pay_verify(self, tenant, body, reference):
		"""The payer is back from Paystack: ask it now (a missed webhook loses nothing) and settle the invoice."""
		ref = self.own_reference(tenant, reference)
		if not self.ledger.invoice_attempt(ref):
			raise ApiError("not an invoice payment of this client", 404)
		data = self.client(self.env_of(tenant)).verify(ref)
		return self.json({"status": str(data.get("status")), **self.confirm_invoice_payment(tenant, self.env_of(tenant), data)})

	def api_invoices(self, tenant, body):
		"""The client's renewal (Annual) and maintenance (Own) invoices, newest first, with whether the Master has recorded the payment."""
		out = []
		for r in self.ledger.renewal_invoices(tenant["id"], self.env_of(tenant)):
			inv = json.loads(r["snapshot"])["invoice"]
			out.append({"id": r["id"], "number": r["number"], "kind": r["kind"], "covers_from": r["covers_from"], "gross": billing.to_naira(inv["gross"]),
			            "title": inv["title"], "paid": r["paid_at"] is not None, "reminders": self.ledger.invoice_reminders(r["number"])})
		return self.json({"invoices": out})

	def api_invoice_doc(self, tenant, body, number):
		row = self.ledger.renewal_invoice(tenant["id"], self.env_of(tenant), number)
		if not row:
			raise ApiError("no such invoice", 404)
		return Response(statements_mod.pdf(statements_mod.invoice_html(json.loads(row["snapshot"]))), status=200, content_type="application/pdf",
		                headers={"Content-Disposition": f'inline; filename="{number}.pdf"'})

	def api_receipts(self, tenant, body):
		"""The client's receipts for licence credit (one per top-up payment), newest first."""
		env = self.env_of(tenant)
		statements_mod.issue_receipts(self.ledger, tenant["id"], env, client_name=tenant.get("display_name") or tenant["id"])  # a top-up just credited
		out = []
		for r in self.ledger.receipts(tenant["id"], env):
			snap = json.loads(r["snapshot"])
			out.append({"number": r["number"], "entry_id": r["entry_id"], "amount": billing.to_naira(snap["amount"]), "paid_on": snap["paid_on"],
			            "reference": snap["reference"], "invoice_number": snap.get("invoice_number"),
			            "balance_after": billing.to_naira(snap["balance_after"]) if snap.get("balance_after") is not None else None})
		return self.json({"receipts": out})

	def api_receipt_doc(self, tenant, body, number):
		row = self.ledger.receipt(tenant["id"], self.env_of(tenant), number)
		if not row:
			raise ApiError("no such receipt", 404)
		return Response(statements_mod.pdf(statements_mod.receipt_html(json.loads(row["snapshot"]))), status=200, content_type="application/pdf",
		                headers={"Content-Disposition": f'inline; filename="{number}.pdf"'})

	def api_wallet(self, tenant, body):
		"""The client's prepaid subscription credit: balance, what is expected, whether the licence has been activated, the last entries."""
		found = licence_mod.payload(self.cfg, tenant) or {}
		out = wallet_mod.summary(self.ledger, tenant["id"], self.env_of(tenant), found.get("plan"), found.get("terms"))
		day = self.today() if callable(self.today) else (self.today or dt.date.today())
		bank = ps_mod.bank_details(self.ledger, day)  # Flexsource's own account: entered with `platform-setting`, None until all three are set
		out["transfer"] = {**bank, "reference": f"{tenant['short_code']}-LIC"} if bank else None  # the narration the client must use
		return self.json(out)

	def api_status(self, tenant, body):
		st = self.licence(tenant)
		env = self.env_of(tenant)
		sub = self.ledger.subaccount(tenant["id"], env)
		return self.json({"tenant": tenant["id"], "environment": env, "key": env if self.cfg.key_status(env) == "ok" else self.cfg.key_status(env),
		                  "licence": st.status, "payments_open": st.payments_open,
		                  "subaccount": bool(sub), "subaccount_verified": bool(sub and sub["verified"]), "dva": self.cfg.dva_enabled,
		                  "split_status": ("disabled" if sub["status"] == "disabled" else "active") if sub else "not_configured",
		                  "no_subaccount_test": self.no_subaccount_allowed(tenant)})

	# -- "Test Paystack" (spec 6, phase 3b) ------------------------------------------------------------------------

	# -- the Master console's read-only views (console v1) ------------------------------------------------------------
	def console_tenant(self, tid: str) -> dict:
		t = next((t for t in self.tenants().values() if t["id"] == tid), None)
		if not t:
			raise ApiError("no such client", 404)
		return t

	def api_console_clients(self, _console, body):
		return self.json(console_api.clients(self))

	def api_console_platform(self, _console, body):
		return self.json(console_api.platform(self))

	def api_console_client(self, _console, body, tid):
		return self.json(console_api.client(self, self.console_tenant(tid)))

	def api_console_statement_doc(self, _console, body, tid, period, doc):
		return self.api_statement_doc(self.console_tenant(tid), body, period, doc)

	def api_console_invoice_doc(self, _console, body, tid, number):
		return self.api_invoice_doc(self.console_tenant(tid), body, number)

	def api_console_receipt_doc(self, _console, body, tid, number):
		return self.api_receipt_doc(self.console_tenant(tid), body, number)

	def api_selftest(self, tenant, body):
		"""Each check in plain words, pass or fail: the key, its environment, the webhook URL, and (when asked) a signed fake
		charge.success sent to our own public URL through Cloudflare and NPM. The key is never in the answer."""
		env = self.env_of(tenant)
		status = self.cfg.key_status(env)
		key_env = key_kind(self.cfg._stored_key(env)) if status != "none" else "none"  # the kind of key in the file, never the key
		account_env = self.ACCOUNT_ENV.get(str(body.get("account_environment") or ""), "")
		url = f"{self.cfg.public_url}/paystack/webhook/{env}"
		checks = []
		key_ok = False
		if status == "none":
			checks.append(check("key", False, f"No Paystack {env} secret key is installed in estavo-hooks."))
		elif status == "mismatch":
			checks.append(check("key", False, f"The {env} key file holds a {key_env} key: refused (a {env} estate needs a {env} key)."))
		else:
			try:
				self.clients[env].verify(SELF_TEST_PREFIX + "KEYCHECK-" + secrets.token_hex(4))
				key_ok = True
			except PaystackError as e:
				key_ok = e.status == 400  # "Transaction reference not found": the key was accepted
				if not key_ok:
					checks.append(check("key", False, f"Paystack did not accept the key: {e}"))
			if key_ok:
				checks.append(check("key", True, "Paystack accepted the secret key (a harmless read: looking up a made-up payment)."))
		env_ok = key_env == env and account_env == env
		detail = f"The key is a {key_env} key; this estate is on {env}"
		detail += f"; its gateway account is {account_env or 'not set'}." if account_env != env else "."
		checks.append(check("environment", env_ok, detail + ("" if env_ok else " They must all match: refused.")))
		checks.append(check("webhook url", True, f"Register this webhook URL in Paystack's {env} settings: {url}"))
		out = {"environment": env, "key_environment": key_env, "webhook_url": url}
		if body.get("send_webhook"):
			if not (key_ok and env_ok):
				checks.append(check("test webhook", False, "Not sent: fix the checks above first."))
			else:
				checks += self.send_self_test(tenant, env, url)
		out.update(ok=all(c["ok"] for c in checks), checks=checks)
		return self.json(out)

	def send_self_test(self, tenant, env, url) -> list:
		nonce = secrets.token_urlsafe(18)
		self.ledger.open_self_test(nonce, tenant["id"], env)
		payload = {"event": "charge.success", "data": {
			"id": 0, "status": "success", "reference": SELF_TEST_PREFIX + nonce, "amount": 100, "currency": "NGN", "domain": env,
			"metadata": {"estavo_self_test": nonce, "tenant": tenant["id"]}}}
		raw = dumps(payload).encode()
		sig = hmac.new(self.cfg.paystack_key(env).encode(), raw, hashlib.sha512).hexdigest()
		try:
			r = self.sender(url, raw, {"Content-Type": "application/json", "x-paystack-signature": sig})
			status = r.status_code
		except requests.RequestException as e:
			return [check("test webhook", False, f"Could not reach {url}: {type(e).__name__}.")]
		result = self.ledger.self_test_result(nonce)
		if not result:
			return [check("test webhook", False, f"Sent to {url}, answered HTTP {status}, but it never reached estavo-hooks' webhook "
			              "listener (check Cloudflare, NPM and ESTAVO_NPM_ADDRESS).")]
		return [check("test webhook", status == 200, f"Sent to {url} and answered HTTP {status}.")] + \
			[dict(c, name="webhook " + c["name"]) for c in result["checks"]]

	def sender(self, url, raw, headers):
		return self.http.post(url, data=raw, headers=headers, timeout=20)

	def api_statement(self, tenant, body):
		return self.json(self.ledger.totals(tenant["id"], environment=self.env_of(tenant)))


def check(name: str, ok: bool, detail: str) -> dict:
	return {"name": name, "ok": bool(ok), "detail": detail}


class ApiError(Exception):
	def __init__(self, message, status=400):
		super().__init__(message)
		self.status = status


def build():
	logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
	hooks = Hooks(Config.from_env())
	every = int(os.environ.get("HOOKS_RETRY_SECONDS", "0") or 0)
	if every > 0:  # only the internal service retries, in one process, so an event is never sent twice at once
		dva_every = int(os.environ.get("HOOKS_DVA_SYNC_SECONDS", "3600") or 0)

		def loop():
			last_dva = 0.0
			last_billing = 0.0
			while True:
				time.sleep(every)
				try:
					hooks.retry_forwards()
				except Exception:
					log.exception("retrying forwards failed")
				try:
					hooks.whatsapp.retry_forwards()
				except Exception:
					log.exception("retrying WhatsApp forwards failed")
				try:
					hooks.netavo.retry_forwards()
				except Exception:
					log.exception("retrying NETAVO forwards failed")
				try:
					hooks.cancel_stale_sweeps()
				except Exception:
					log.exception("closing stale sweeps failed")
				if time.time() - last_billing >= 600:  # the monthly jobs are idempotent; every ten minutes is plenty
					last_billing = time.time()
					try:
						jobs_mod.run_all(hooks)
					except Exception:
						log.exception("the licence credit jobs failed")
				if dva_every and time.time() - last_dva >= dva_every:
					last_dva = time.time()
					try:
						hooks.sync_dvas()
					except Exception:
						log.exception("syncing dedicated accounts with the licences failed")

		threading.Thread(target=loop, name="retry-forwards", daemon=True).start()
	return hooks


_hooks = None


def _get():
	global _hooks
	if _hooks is None:
		_hooks = build()
	return _hooks


def public(environ, start_response):  # gunicorn estavo_hooks.app:public
	return _get().public_app(environ, start_response)


def internal(environ, start_response):  # gunicorn estavo_hooks.app:internal
	return _get().internal_app(environ, start_response)
