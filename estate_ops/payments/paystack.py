"""Paystack "Pay with Transfer" (PwT): the adapter and the webhook endpoint (docs/phase5b-paystack-payments.md).

* base URL https://api.paystack.co for test AND live; the key decides the mode. `Authorization: Bearer <secret key>`.
  `sk_...` is a secret key; `rk_...` a restricted key (only the scopes it was given).
* one temporary account number per payment: POST /charge {email, amount (kobo int), reference (ours, KBE-...),
  bank_transfer: {account_expires_at}, metadata}. 15 minutes to 8 hours; 30 s timeout.
* confirmation: webhook `charge.success`, then GET /transaction/verify/:reference is the source of truth (status, currency, amount in
  kobo, reference). `charge.failed` (and `bank.transfer.rejected`, if Paystack sends it) can mark the session MISMATCH ("rejected").
* webhook signature, raw bytes always, never re-serialised JSON:
    current  header `Paystack-Signature`: `t=<timestamp>,v1=[<key id>:]<signature>`; HMAC-SHA512 over `t + "." + raw body`, keyed with the
             webhook signing secret (`whsec_...`); rejected when `t` is more than 300 s from our clock.
    legacy   header `x-paystack-signature`: HMAC-SHA512 of the raw body keyed with the secret key. NOT accepted for a restricted key
             (a restricted key cannot sign webhooks), so an `rk_` account must have the whsec_ secret set (refused on save otherwise).
* a 401 or 403 from Paystack on any call says "key lacks permission for <endpoint>", so a missing scope is obvious.
Mock mode returns a fake account and never touches the network."""

import hashlib
import hmac
import json
import time
import zlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import frappe
import requests
from frappe.utils import now_datetime

from estate_ops.payments.providers import GatewayAdapter, GatewayError

BASE_URL = "https://api.paystack.co"
TIMEOUT = 30
MAX_BODY = 20 * 1024
TOLERANCE_SECONDS = 300
MIN_SECONDS, MAX_SECONDS = 15 * 60, 8 * 3600
CURRENT_HEADER, LEGACY_HEADER = "Paystack-Signature", "x-paystack-signature"
PAYSTACK_IPS = ("52.31.139.75", "52.49.173.169", "52.214.14.220")
CONNECTION_TEST = ("GET", "/transaction", {"perPage": 1})  # transactions read is a scope we need anyway, so a restricted key needs no balance access
MOCK_VERIFY: dict = {}  # tests and the bench command: {reference: Paystack's `data` object for /transaction/verify}
MOCK_ERRORS: dict = {}  # tests: {endpoint label: HTTP status} to simulate a refused call
SUCCESS_EVENT, FAILED_EVENT, REJECTED_EVENT = "charge.success", "charge.failed", "bank.transfer.rejected"
PROCESSED_EVENTS = (SUCCESS_EVENT, FAILED_EVENT, REJECTED_EVENT)


# -- keys ------------------------------------------------------------------------

def key_kind(key: str) -> str | None:
	"""'secret' (sk_), 'restricted' (rk_) or None."""
	if key.startswith("sk_"):
		return "secret"
	if key.startswith("rk_"):
		return "restricted"
	return None


def key_environment(key: str) -> str | None:
	"""'sandbox' or 'live' when the key's own prefix says so (sk_test_, sk_live_, rk_test_, rk_live_), else None (an rk_ key whose prefix
	is silent: the environment must then be read with Test connection)."""
	for prefix, env in (("sk_test_", "sandbox"), ("rk_test_", "sandbox"), ("sk_live_", "live"), ("rk_live_", "live")):
		if key.startswith(prefix):
			return env
	return None


def key_problem(key: str, environment: str) -> str | None:
	"""Why this key cannot be on an account of this environment, or None."""
	kind = key_kind(key)
	if not kind:
		return "A Paystack key starts with sk_ (secret key) or rk_ (restricted key)."
	seen = key_environment(key)
	if seen and seen != environment:
		return f"This is a {'test' if seen == 'sandbox' else 'live'} key. A {environment} account needs a {'test' if environment == 'sandbox' else 'live'} key."
	if not seen and kind == "secret":
		return f"A Paystack secret key starts sk_test_ or sk_live_; this one shows neither."
	return None  # an rk_ key with no test/live in its prefix is allowed: Test connection reads the environment


# -- signatures -------------------------------------------------------------------

def sign_current(raw: bytes, secret: str, t: int | None = None, key_id: str = "k1") -> str:
	"""A Paystack-Signature header value for this body (also used to sign mock test webhooks)."""
	t = int(time.time()) if t is None else int(t)
	digest = hmac.new(secret.encode(), str(t).encode() + b"." + raw, hashlib.sha512).hexdigest()
	return f"t={t},v1={key_id}:{digest}"


def sign_legacy(raw: bytes, secret: str) -> str:
	return hmac.new(secret.encode(), raw, hashlib.sha512).hexdigest()


def _parse_current(value: str) -> tuple:
	"""(timestamp or None, [signature, ...]) from `t=...,v1=[keyid:]sig[,v1=...]`."""
	t, sigs = None, []
	for part in (value or "").split(","):
		name, _, rest = part.strip().partition("=")
		if name == "t":
			try:
				t = int(rest)
			except ValueError:
				t = None
		elif name == "v1" and rest:
			sigs.append(rest.rsplit(":", 1)[-1].strip().lower())  # the key id, if present, is before the last colon
	return t, sigs


# -- the adapter ------------------------------------------------------------------

class PaystackAdapter(GatewayAdapter):
	def __init__(self, account):
		self.account = account
		self.environment = account.environment
		self.mock = bool(account.mock_mode)
		self.last_raw = None  # the last decoded JSON answer (for reporting the response shape; it never holds our key)

	def secret(self) -> str:
		return self.account.get_password("secret_key", raise_exception=False) or ""

	def webhook_secret(self) -> str:
		return self.account.get_password("webhook_signing_secret", raise_exception=False) or ""

	def restricted(self) -> bool:
		return key_kind(self.secret()) == "restricted"

	# -- raw HTTP ------------------------------------------------------------
	def _request(self, method: str, path: str, body: dict | None = None, params: dict | None = None, label: str | None = None) -> dict:
		label = label or path
		secret = self.secret()
		if not secret:
			raise GatewayError("This gateway account has no secret key.")
		if self.mock:
			status = MOCK_ERRORS.get(label)
			if status in (401, 403):
				raise GatewayError(f"key lacks permission for {label} (HTTP {status})")
			raise GatewayError("Mock mode: no call is made to Paystack.")
		headers = {"Authorization": f"Bearer {secret}", "Content-Type": "application/json"}
		try:
			response = requests.request(method, BASE_URL + path, headers=headers, params=params, data=None if body is None else json.dumps(body, separators=(",", ":")), timeout=TIMEOUT)
		except requests.RequestException as e:
			raise GatewayError(f"Paystack request failed: {type(e).__name__}") from None
		if response.status_code in (401, 403):
			raise GatewayError(f"key lacks permission for {label} (HTTP {response.status_code})")
		try:
			decoded = response.json()
		except ValueError:
			raise GatewayError("Paystack returned something that is not JSON.") from None
		if not isinstance(decoded, dict):
			raise GatewayError("Paystack returned an unexpected response.")
		self.last_raw = decoded
		if response.status_code >= 400 or decoded.get("status") is False:
			raise GatewayError(f"Paystack refused {label}: " + str(decoded.get("message") or f"HTTP {response.status_code}")[:200])
		return decoded

	# -- the interface -------------------------------------------------------
	def create_transfer_session(self, amount_kobo: int, duration_seconds: int, reference: str, email: str, metadata: dict | None = None) -> dict:
		seconds = max(MIN_SECONDS, min(MAX_SECONDS, int(duration_seconds)))
		if self.mock:
			return {
				"account_number": "9100" + str(abs(zlib.crc32(reference.encode())))[:6].zfill(6),
				"account_name": "ESTAVO (MOCK)",
				"bank": "Test Bank (Mock, no Paystack call)",
				"expected_amount": f"{Decimal(amount_kobo) / 100:.2f}",
				"expires_at": (now_datetime() + timedelta(seconds=seconds)).isoformat(),
			}
		expires = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
		out = self._request(
			"POST", "/charge",
			{"email": email, "amount": int(amount_kobo), "reference": reference, "bank_transfer": {"account_expires_at": expires}, "metadata": metadata or {}},
			label="/charge",
		)
		data = out.get("data")
		if not isinstance(data, dict) or not data.get("account_number"):
			raise GatewayError("Paystack could not issue a transfer account: " + str(out.get("message") or (data or {}).get("status") or "unknown error")[:200])
		bank = data.get("bank")
		return {
			"account_number": str(data["account_number"]), "account_name": data.get("account_name"), "bank": (bank.get("name") if isinstance(bank, dict) else bank) or None,
			"expected_amount": f"{Decimal(amount_kobo) / 100:.2f}", "expires_at": data.get("account_expires_at") or expires,
		}

	def verify_transaction(self, reference: str) -> dict:
		"""GET /transaction/verify/:reference: Paystack's `data` object (status, amount in kobo, currency, reference, id, gateway_response, ...)."""
		if self.mock:
			if "/transaction/verify/:reference" in MOCK_ERRORS:
				raise GatewayError(f"key lacks permission for /transaction/verify/:reference (HTTP {MOCK_ERRORS['/transaction/verify/:reference']})")
			if reference not in MOCK_VERIFY:
				raise GatewayError("Mock mode: no verify answer was set up for this reference.")
			return dict(MOCK_VERIFY[reference])
		out = self._request("GET", "/transaction/verify/" + requests.utils.quote(reference, safe=""), label="/transaction/verify/:reference")
		return out.get("data") if isinstance(out.get("data"), dict) else {}

	def verify_webhook(self, payload, signature=None):
		"""`payload` is the RAW body (bytes); `signature` a dict {"current": <Paystack-Signature>, "legacy": <x-paystack-signature>}.
		Returns the name of the header that verified, or None. (Squad's adapter takes parsed JSON and one header; Paystack signs the raw bytes.)"""
		if not isinstance(payload, (bytes, bytearray)) or not isinstance(signature, dict):
			return None
		whsec, key = self.webhook_secret(), self.secret()
		current = (signature.get("current") or "").strip()
		if whsec and current:
			t, sigs = _parse_current(current)
			if t is not None and sigs:
				seconds = t / 1000 if t > 10**11 else t  # tolerate milliseconds
				if abs(time.time() - seconds) <= TOLERANCE_SECONDS:
					expected = hmac.new(whsec.encode(), str(t).encode() + b"." + bytes(payload), hashlib.sha512).hexdigest()
					if any(hmac.compare_digest(expected, s) for s in sigs):
						return CURRENT_HEADER
		legacy = (signature.get("legacy") or "").strip().lower()
		if legacy and key and not self.restricted():  # a restricted key cannot sign webhooks: the legacy scheme is off for it
			if hmac.compare_digest(sign_legacy(bytes(payload), key), legacy):
				return LEGACY_HEADER
		return None

	def parse_webhook(self, payload: dict) -> dict:
		"""The event as the shared processing code reads it. The amount here is the WEBHOOK's own claim; the money is only ever
		posted from the verify call's answer."""
		data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
		return {
			"reference": str(data.get("reference") or ""), "gateway_ref": str(data["id"]) if data.get("id") not in (None, "") else None,
			"status": str(data.get("status") or "UNKNOWN").upper(), "amount": _naira(data.get("amount")), "event": str(payload.get("event") or ""),
			**_payer(data),
		}

	def norm_from_verify(self, data: dict, reference: str) -> dict:
		"""Shared-processing `norm` from the verify answer: SUCCESS only when Paystack confirms success, in NGN, for OUR reference."""
		problems = []
		if str(data.get("status") or "").lower() != "success":
			problems.append(f"status {data.get('status')!r}")
		if str(data.get("currency") or "").upper() != "NGN":
			problems.append(f"currency {data.get('currency')!r}")
		if str(data.get("reference") or "") != reference:
			problems.append("reference differs")
		return {
			"reference": reference, "gateway_ref": str(data["id"]) if data.get("id") not in (None, "") else None,
			"status": "SUCCESS" if not problems else "NOT_CONFIRMED: " + ", ".join(problems), "amount": _naira(data.get("amount")), **_payer(data),
		}

	def create_pool_account(self) -> dict:
		return {"ok": False, "status": None, "message": "Paystack Pay with Transfer has no pool: an account is issued for each payment."}

	def query_pool_count(self) -> int | None:
		return None

	def query_reference(self, reference: str) -> list:
		data = self.verify_transaction(reference)
		if not data:
			return []
		norm = self.norm_from_verify(data, reference)
		raw = str(data.get("status") or "").upper()
		status = "SUCCESS" if norm["status"] == "SUCCESS" else ("UNCONFIRMED" if raw == "SUCCESS" else raw)  # "success" in the wrong currency or for another reference is not a success
		return [{"status": status, "gateway_ref": norm["gateway_ref"], "reference": str(data.get("reference") or "") or None,
			"amount": norm["amount"], "sender_name": norm.get("sender_name"), "paid_at": norm.get("paid_at")}]

	def test_connection(self) -> str:
		"""GET /transaction?perPage=1 (works for sk_ and rk_ keys alike; needs only the Transactions read scope). The environment comes from
		the key's prefix when it shows one, else from the `domain` of the transaction returned."""
		if self.mock:
			return "Mock mode is on: no call was made to Paystack."
		key = self.secret()
		out = self._request("GET", "/transaction", params={"perPage": 1}, label="/transaction")
		rows = out.get("data") if isinstance(out.get("data"), list) else []
		seen, how = key_environment(key), "the key's prefix"
		if not seen:
			domain = str((rows[0] or {}).get("domain") or "").lower() if rows and isinstance(rows[0], dict) else ""
			seen, how = {"test": "sandbox", "live": "live"}.get(domain), "the transaction returned"
		if not seen:
			return ("OK: Paystack accepted the key, but the environment could not be read (the key's prefix is silent and the account has no "
				f"transactions yet). It is set to {self.environment}; confirm it in the Paystack dashboard.")
		if seen != self.environment:
			raise GatewayError(f"This account is set to {self.environment}, but {how} says {seen}. Fix the account's environment or use the right key.")
		return f"OK: Paystack accepted the {key_kind(key) or ''} key ({self.environment}, read from {how})."


def _naira(kobo):
	"""Paystack amounts are kobo integers; the shared code works in naira Decimals."""
	try:
		return Decimal(str(kobo)) / 100 if kobo not in (None, "") else None
	except InvalidOperation:
		return None


def _payer(data: dict) -> dict:
	auth = data.get("authorization") if isinstance(data.get("authorization"), dict) else {}
	from estate_ops.payments.squad import _local_time

	return {
		"sender_name": str(auth.get("sender_name") or auth.get("account_name") or "") or None, "sender_bank": str(auth.get("sender_bank") or auth.get("bank") or "") or None,
		"paid_at": _local_time(data.get("paid_at") or data.get("paidAt") or data.get("transaction_date")),
	}


# -- the endpoint ----------------------------------------------------------------

@frappe.whitelist(allow_guest=True, methods=["POST"])
def webhook():
	"""POST /api/method/estate_ops.payments.paystack.webhook

	The one permanent URL, with no account in it. Verify (raw bytes) -> store the raw Gateway Event -> answer 200 -> process in the
	background. See `handle_webhook`."""
	from estate_ops.payments import processing

	ip = processing.client_ip_of_request()
	is_test = bool(frappe.get_request_header(processing.SMOKE_TEST_HEADER)) and ip in processing.LOOPBACK
	headers = {"current": frappe.get_request_header(CURRENT_HEADER) or "", "legacy": frappe.get_request_header(LEGACY_HEADER) or ""}
	status, detail = handle_webhook(frappe.request.get_data() or b"", headers, ip, is_test)
	frappe.local.response["http_status_code"] = status
	return {"status": "ok" if status < 400 else "error", "detail": detail}


def paystack_accounts(only_enabled: bool = True) -> list:
	filters = {"provider": "Paystack"}
	if only_enabled:
		filters["enabled"] = 1
	return [frappe.get_doc("Estate Payment Gateway", n) for n in frappe.get_all("Estate Payment Gateway", filters=filters, pluck="name", order_by="creation")]


def _headers_seen(headers: dict) -> str:
	return "+".join(n for n, k in ((CURRENT_HEADER, "current"), (LEGACY_HEADER, "legacy")) if (headers.get(k) or "").strip()) or "none"


def handle_webhook(raw: bytes, headers: dict, client_ip: str | None = None, is_test: bool = False) -> tuple:
	"""(http status, detail). `headers` = {"current": Paystack-Signature value, "legacy": x-paystack-signature value}."""
	from estate_ops.payments import processing

	if len(raw) > MAX_BODY:
		return 413, "body too large"
	try:
		payload = json.loads(raw.decode("utf-8"))
	except Exception:
		return 400, "bad payload"
	if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
		return 400, "bad payload"
	text = raw.decode("utf-8", "replace")
	event_type = str(payload.get("event") or "")[:60]
	reference = str(payload["data"].get("reference") or "")
	seen = _headers_seen(headers)
	why = "missing signature" if seen == "none" else "bad signature"

	issuer = frappe.db.get_value("Gateway Transaction", {"our_ref": reference}, "gateway_account") if reference else None
	candidates = [frappe.get_doc("Estate Payment Gateway", issuer)] if issuer else paystack_accounts()
	if issuer and frappe.db.get_value("Estate Payment Gateway", issuer, "provider") != "Paystack":
		processing.record_rejection(reference, text, "this reference belongs to a Squad session", client_ip, is_test)
		return 401, "bad signature"
	for account in candidates:
		scheme = PaystackAdapter(account).verify_webhook(raw, headers)
		if not scheme:
			continue
		if not _ip_allowed(account, client_ip):
			processing.record_rejection(reference, text, f"source address not on Paystack's list (enforced on {account.name})", client_ip, is_test)
			return 403, "address not allowed"
		return _accept(account, payload, text, event_type, reference, scheme, seen, client_ip)
	processing.record_rejection(reference, text, why + (f" (session issued by {issuer})" if issuer else " (unknown reference)") + f"; headers: {seen}", client_ip, is_test)
	return 401, "bad signature"


def _ip_allowed(account, client_ip: str | None) -> bool:
	return not int(account.get("enforce_source_ip") or 0) or (client_ip or "") in PAYSTACK_IPS


def _accept(account, payload: dict, text: str, event_type: str, reference: str, scheme: str, seen: str, client_ip: str | None) -> tuple:
	"""Verified: store the raw event, answer 200, queue the work. A refund.* event is only stored."""
	from estate_ops.payments import processing
	from estate_ops.payments.service_user import as_gateway

	norm = PaystackAdapter(account).parse_webhook(payload)
	known = bool(frappe.db.exists("Gateway Transaction", {"our_ref": reference, "gateway_account": account.name}))
	with as_gateway():
		event = processing.record_event(account.name, norm, text, "webhook", client_ip=client_ip, event_type=event_type)
		note = f"headers received: {seen}; verified by {scheme}"
		if client_ip and client_ip not in PAYSTACK_IPS:
			note += f"; source address {client_ip} is not on Paystack's list"
		if event_type.startswith("refund."):
			result = "stored, no action taken (refund events are not acted on yet)"
		elif event_type not in PROCESSED_EVENTS:
			result = "stored, event type not acted on"
		elif not known:
			result = "unknown reference"
		else:
			result = "queued"
		frappe.db.set_value("Gateway Event", event, {"process_result": result[:140], "signature_header": scheme, "signature_note": note[:500], "processed": 0})
		frappe.db.commit()
	if result == "queued":
		_enqueue(account.name, reference, event_type, event)
	return 200, result


def _enqueue(account: str, reference: str, event_type: str, event: str) -> None:
	"""Background processing, deduplicated on (gateway account, reference, event type). Under tests it runs at once."""
	if frappe.flags.in_test:
		process_stored_event(event)
		return
	frappe.enqueue(
		"estate_ops.payments.paystack.process_stored_event", queue="short", event_name=event, enqueue_after_commit=True,
		job_id=f"paystack:{account}:{reference}:{event_type}", deduplicate=True,
	)


# -- processing (background) -----------------------------------------------------

def process_stored_event(event_name: str):
	"""Work on one stored, verified event. Safe to run twice (the shared code locks the session and posts once)."""
	from estate_ops.payments import processing
	from estate_ops.payments.service_user import as_gateway

	event = frappe.get_doc("Gateway Event", event_name)
	account = frappe.get_doc("Estate Payment Gateway", event.gateway_account)
	adapter = PaystackAdapter(account)
	payload = json.loads(event.raw_payload)
	kind, reference = str(payload.get("event") or ""), str((payload.get("data") or {}).get("reference") or "")
	with as_gateway():
		if kind == SUCCESS_EVENT:
			return _on_success(account, adapter, event_name, reference)
		if kind == FAILED_EVENT:
			return _on_failed(account, adapter, event_name, reference, payload)
		if kind == REJECTED_EVENT:
			return _mark_rejected(account, event_name, reference, str((payload.get("data") or {}).get("gateway_response") or payload["data"].get("message") or "rejected by the bank"))
	return None


def _result(event_name: str, text: str) -> None:
	frappe.db.set_value("Gateway Event", event_name, "process_result", text[:140])
	frappe.db.commit()


def _on_success(account, adapter, event_name: str, reference: str):
	from estate_ops.payments import processing

	try:
		verified = adapter.verify_transaction(reference)
	except GatewayError as e:
		_result(event_name, f"verify call failed, left for the missed-payment check: {e}")  # nothing posted from the webhook's own claim
		return None
	norm = adapter.norm_from_verify(verified, reference)
	return processing.process_event(account, norm, event_name)


def _on_failed(account, adapter, event_name: str, reference: str, payload: dict):
	"""charge.failed: like bank.transfer.rejected, but only if /transaction/verify confirms the transaction failed."""
	try:
		verified = adapter.verify_transaction(reference)
	except GatewayError as e:
		_result(event_name, f"charge.failed not confirmed (verify call failed), nothing changed: {e}")
		return None
	if str(verified.get("status") or "").lower() != "failed":
		_result(event_name, f"charge.failed not confirmed by verify (status {verified.get('status')!r}), nothing changed")
		return None
	reason = str(verified.get("gateway_response") or (payload.get("data") or {}).get("gateway_response") or "failed")
	return _mark_rejected(account, event_name, reference, reason, amount=_naira(verified.get("amount")))


def _mark_rejected(account, event_name: str, reference: str, reason: str, amount=None):
	from estate_ops.payments import processing

	name = frappe.db.get_value("Gateway Transaction", {"our_ref": reference, "gateway_account": account.name}, "name")
	if not name:
		_result(event_name, "unknown reference")
		return 200, "unknown reference"
	status = frappe.db.sql("select status from `tabGateway Transaction` where name = %s for update", name)[0][0]
	if status not in processing.OPEN:
		_result(event_name, f"ignored: session is {status}")
		return 200, "already resolved"
	extra = {"mismatch_amount": float(amount)} if amount else {}
	processing.set_status(name, "MISMATCH", f"rejected: {reason}"[:140], gateway_reason=reason[:300], **extra)
	_result(event_name, f"MISMATCH (rejected): {reason}")
	return 200, "rejected recorded"
