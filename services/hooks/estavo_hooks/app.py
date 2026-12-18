"""estavo-hooks' two listeners (spec 4.1).

* public_app: only POST /paystack/webhook, from Paystack's webhook IPs, with a valid x-paystack-signature. Anything else
  gets the same bare 404. A verified event is stored raw, routed to its tenant by reference prefix (or by DVA account
  number), its shares recorded, and forwarded to the tenant's site signed with that site's credential.
* public_app also serves GET/POST /whatsapp/webhook, Meta's callback for every tenant's number (estavo_hooks.whatsapp).
* internal_app: the API for the tenant sites, on the estavo Docker network only (no published port). Each site
  authenticates with its own token; a reference outside the caller's prefix is refused; new sessions are refused past
  the tenant's licence payment cut-off, without a subaccount, or (on live keys) before it is verified.
"""

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import threading
import time

import requests
from werkzeug.exceptions import HTTPException
from werkzeug.routing import Map, Rule
from werkzeug.wrappers import Request, Response

from estavo_hooks import licence as licence_mod
from estavo_hooks.config import Config, load_tenants
from estavo_hooks.ledger import Ledger, dumps
from estavo_hooks.paystack import Paystack, PaystackError, signature_ok
from estavo_hooks.whatsapp import WhatsApp

log = logging.getLogger("estavo_hooks")
PREFIX = re.compile(r"^([A-Z]{3,4})-")
FORWARD_PATH = "/api/method/estate_ops.payments.hooks_client.event"
MAX_BODY = 256 * 1024


def not_found():
	return Response("Not Found", status=404, content_type="text/plain")


def prefix_of(reference: str) -> str | None:
	m = PREFIX.match(reference or "")
	return m.group(1) if m else None


def sign_for_site(token: str, body: bytes, ts: int | None = None) -> tuple:
	ts = int(time.time() if ts is None else ts)
	return str(ts), hmac.new(token.encode(), str(ts).encode() + b"." + body, hashlib.sha256).hexdigest()


class Hooks:
	def __init__(self, cfg: Config, ledger: Ledger | None = None, paystack: Paystack | None = None, http=None, today=None):
		self.cfg = cfg
		cfg.data_dir.mkdir(parents=True, exist_ok=True)
		self.ledger = ledger or Ledger(cfg.data_dir / "ledger.sqlite")
		self.paystack = paystack or Paystack(cfg.paystack_key, cfg.paystack_base)
		self.http = http or requests.Session()
		self.today = today  # tests pin the date
		self._tenants, self._loaded = {}, 0.0
		self.whatsapp = WhatsApp(self)

	# -- tenants --------------------------------------------------------------------------------------------------
	def tenants(self) -> dict:
		if time.time() - self._loaded > 30:  # the registry is re-read every 30 s
			self._tenants, self._loaded = load_tenants(self.cfg), time.time()
		return self._tenants

	def tenant_by_site(self, site: str):
		return next((t for t in self.tenants().values() if t["site_name"] == site), None)

	def licence(self, tenant):
		return licence_mod.current(self.cfg, tenant, self.today() if callable(self.today) else self.today)

	# -- client address -------------------------------------------------------------------------------------------
	def client_ip(self, request: Request) -> str:
		remote = request.remote_addr or ""
		cf = request.headers.get("CF-Connecting-IP", "").strip()
		if cf and self._trusted(remote):
			return cf
		return remote

	def _trusted(self, addr: str) -> bool:
		try:
			ip = ipaddress.ip_address(addr)
		except ValueError:
			return False
		return any(ip in ipaddress.ip_network(p, strict=False) for p in self.cfg.trusted_proxies)

	# == public listener ==========================================================================================
	def public_app(self, environ, start_response):
		request = Request(environ)
		if request.path == "/whatsapp/webhook" and request.method in ("GET", "POST"):
			return self.whatsapp.handle(request)(environ, start_response)
		if request.path != "/paystack/webhook" or request.method != "POST":
			return not_found()(environ, start_response)
		return self.paystack_webhook(request)(environ, start_response)

	def paystack_webhook(self, request: Request) -> Response:
		ip = self.client_ip(request)
		if ip not in self.cfg.webhook_ips:
			self.ledger.add_event(ip=ip, valid=False, reason="source IP not Paystack's")
			return not_found()
		if (request.content_length or 0) > MAX_BODY:
			self.ledger.add_event(ip=ip, valid=False, reason="body too large")
			return not_found()
		raw = request.get_data(cache=False)
		if not signature_ok(raw, request.headers.get("x-paystack-signature", ""), self.cfg.paystack_key()):
			self.ledger.add_event(ip=ip, valid=False, reason="bad signature")
			return not_found()
		try:
			payload = json.loads(raw)
			data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
		except (ValueError, AttributeError):
			self.ledger.add_event(ip=ip, valid=False, reason="not JSON")
			return not_found()
		event = str(payload.get("event") or "")
		reference = str(data.get("reference") or "")
		tenant, reason = self.route(event, data)
		event_id = self.ledger.add_event(ip=ip, valid=True, reason=reason, event=event, reference=reference,
		                                 tenant=tenant["id"] if tenant else "", raw=raw.decode("utf-8", "replace"))
		if not tenant:
			log.warning("unrouted Paystack event %s (%s): %s", event_id, event, reason)
			return Response("ok", status=200)  # kept and reported, never dropped (spec 4.1)
		if event == "charge.success":
			self.ledger.record_shares(tenant["id"], data)
		self.forward(event_id, tenant, raw)
		return Response("ok", status=200)

	def route(self, event: str, data: dict):
		"""(tenant, reason): by our reference prefix, else by DVA account number or customer code."""
		tenants = self.tenants()
		code = prefix_of(str(data.get("reference") or ""))
		if code:
			t = tenants.get(code)
			if not t:
				return None, f"unknown prefix {code}"
			if not self._subaccount_matches(t, data):
				return None, f"subaccount does not match tenant {t['id']}"
			return t, "prefix"
		for number in self._dva_numbers(data):
			row = self.ledger.dva(number)
			if row and row["tenant"] in {t["id"] for t in tenants.values()}:
				t = next(t for t in tenants.values() if t["id"] == row["tenant"])
				if not self._subaccount_matches(t, data):
					return None, f"subaccount does not match tenant {t['id']}"
				return t, "dva"
		cust = data.get("customer") if isinstance(data.get("customer"), dict) else {}
		if cust.get("customer_code"):
			row = self.ledger.dva_by_customer(cust["customer_code"])
			if row:
				t = next((t for t in tenants.values() if t["id"] == row["tenant"]), None)
				if t and self._subaccount_matches(t, data):
					return t, "dva customer"
		return None, "no prefix and no known DVA"

	def _subaccount_matches(self, tenant, data) -> bool:
		sub = data.get("subaccount") if isinstance(data.get("subaccount"), dict) else {}
		code = sub.get("subaccount_code")
		if not code:
			return True  # events without a split (refunds, transfers) carry none
		mine = self.ledger.subaccount(tenant["id"])
		return bool(mine) and mine["code"] == code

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

	def forward(self, event_id: int, tenant: dict, raw: bytes) -> bool:
		token = self.cfg.site_token(tenant["site_name"])
		if not token:
			self.ledger.mark_forwarded(event_id, False, "no site credential")
			return False
		ts, sig = sign_for_site(token, raw)
		try:
			r = self.http.post(self.cfg.frontend + FORWARD_PATH, data=raw, timeout=20,
			                   headers={"Host": tenant["site_name"], "Content-Type": "application/json",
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
			if t and self.forward(ev["id"], t, ev["raw"].encode()):
				sent += 1
		return sent

	# == internal listener ========================================================================================
	URLS = Map([
		Rule("/v1/initialize", endpoint="initialize", methods=["POST"]),
		Rule("/v1/verify/<reference>", endpoint="verify", methods=["GET"]),
		Rule("/v1/refund", endpoint="refund", methods=["POST"]),
		Rule("/v1/dva", endpoint="dva", methods=["POST"]),
		Rule("/v1/status", endpoint="status", methods=["GET"]),
		Rule("/v1/statement", endpoint="statement", methods=["GET"]),
		Rule("/health", endpoint="health", methods=["GET"]),
	])

	def internal_app(self, environ, start_response):
		request = Request(environ)
		try:
			endpoint, args = self.URLS.bind_to_environ(environ).match()
		except HTTPException:
			return not_found()(environ, start_response)
		if endpoint == "health":
			return self.json({"ok": True, "key": self.cfg.key_mode()})(environ, start_response)
		tenant = self.authenticate(request)
		if not tenant:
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
		return self.tenant_by_site(site)

	@staticmethod
	def json(obj, status=200) -> Response:
		return Response(dumps(obj), status=status, content_type="application/json")

	def own_reference(self, tenant, reference: str) -> str:
		if prefix_of(reference) != tenant["short_code"]:
			raise ApiError(f"reference is outside {tenant['short_code']}-", 403)
		return reference

	def collection(self, tenant) -> dict:
		"""Why this tenant may not start a payment now, or the subaccount to start it with."""
		st = self.licence(tenant)
		if not st.payments_open:
			raise ApiError("payments are closed for this estate's licence", 409)
		sub = self.ledger.subaccount(tenant["id"])
		if not sub:
			raise ApiError("this estate has no Paystack subaccount yet", 409)
		if self.cfg.key_mode() == "live" and not sub["verified"]:
			raise ApiError("subaccount awaiting verification", 409)
		return {"subaccount": sub["code"], "method": st.method or "company"}

	def api_initialize(self, tenant, body):
		ref = self.own_reference(tenant, str(body.get("reference") or ""))
		amount = int(body.get("amount_kobo") or 0)
		fee = int(body.get("flexsource_fee_kobo") or 0)
		if amount <= 0 or fee < 0 or fee > amount:
			raise ApiError("bad amount", 400)
		c = self.collection(tenant)
		if c["method"] == "company" and fee:
			raise ApiError("a company-paid estate takes no Flexsource share per payment", 400)
		request = {"email": str(body.get("email") or ""), "amount": amount, "reference": ref, "currency": "NGN",
		           "subaccount": c["subaccount"], "transaction_charge": fee, "bearer": "subaccount",
		           "metadata": {**(body.get("metadata") or {}), "tenant": tenant["id"]}}
		if body.get("callback_url"):
			request["callback_url"] = str(body["callback_url"])
		if body.get("channels"):
			request["channels"] = [ch for ch in body["channels"] if ch in ("card", "bank", "ussd", "bank_transfer", "qr")]
		subaccount = c["subaccount"]
		try:
			data = self.paystack.initialize(**request)
		except PaystackError:
			if fee != amount:
				raise
			# 9.3: a payment of fee only, refused with the whole amount as transaction_charge: it goes without a subaccount
			for key in ("subaccount", "transaction_charge", "bearer"):
				request.pop(key)
			request["metadata"]["fee_only"] = True
			data = self.paystack.initialize(**request)
			subaccount = None
		return self.json({"authorization_url": data.get("authorization_url"), "access_code": data.get("access_code"),
		                  "reference": data.get("reference") or ref, "subaccount": subaccount, "transaction_charge": fee})

	def api_verify(self, tenant, body, reference):
		ref = self.own_reference(tenant, reference)
		data = self.paystack.verify(ref)
		if not self._subaccount_matches(tenant, data):
			raise ApiError("the transaction belongs to another subaccount", 409)
		share = self.ledger.record_shares(tenant["id"], data) if str(data.get("status")).lower() == "success" else None
		keep = ("id", "status", "reference", "amount", "currency", "paid_at", "channel", "gateway_response", "fees",
		        "fees_split", "customer", "authorization", "metadata", "requested_amount")
		return self.json({"data": {k: data.get(k) for k in keep if k in data}, "share": share})

	def api_refund(self, tenant, body):
		ref = self.own_reference(tenant, str(body.get("reference") or ""))
		amount = int(body.get("amount_kobo") or 0) or None
		data = self.paystack.refund(ref, amount, str(body.get("note") or ""))
		self.ledger.add_refund(tenant["id"], ref, amount, str(data.get("status") or ""), str(body.get("by") or ""))
		return self.json({"status": data.get("status"), "id": data.get("id")})

	def api_dva(self, tenant, body):
		if not self.cfg.dva_enabled:
			raise ApiError("bank transfer by dedicated account is not offered yet", 409)
		c = self.collection(tenant)
		email = str(body.get("email") or "")
		customer = self.paystack.create_customer(email=email, first_name=body.get("first_name") or "", last_name=body.get("last_name") or "",
		                                         phone=body.get("phone") or "")
		acct = self.paystack.dedicated_account(customer=customer.get("customer_code"), preferred_bank=body.get("preferred_bank") or "wema-bank",
		                                       subaccount=c["subaccount"])
		number = str(acct.get("account_number") or "")
		bank = (acct.get("bank") or {}).get("name") if isinstance(acct.get("bank"), dict) else acct.get("bank")
		self.ledger.add_dva(number, tenant["id"], customer.get("customer_code") or "", str(body.get("customer") or ""), bank or "")
		return self.json({"account_number": number, "account_name": acct.get("account_name"), "bank": bank})

	def api_status(self, tenant, body):
		st = self.licence(tenant)
		sub = self.ledger.subaccount(tenant["id"])
		return self.json({"tenant": tenant["id"], "key": self.cfg.key_mode(), "licence": st.status, "payments_open": st.payments_open,
		                  "subaccount": bool(sub), "subaccount_verified": bool(sub and sub["verified"]), "dva": self.cfg.dva_enabled})

	def api_statement(self, tenant, body):
		return self.json(self.ledger.totals(tenant["id"]))


class ApiError(Exception):
	def __init__(self, message, status=400):
		super().__init__(message)
		self.status = status


def build():
	logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
	hooks = Hooks(Config.from_env())
	every = int(os.environ.get("HOOKS_RETRY_SECONDS", "0") or 0)
	if every > 0:  # only the internal service retries, in one process, so an event is never sent twice at once
		def loop():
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
