"""The site's side of estavo-hooks (spec 4.1, 6). The site never holds the Paystack key: it starts, verifies and refunds
payments through estavo-hooks' internal API (on the estavo Docker network, authenticated with this site's own token),
and receives Paystack's events forwarded by estavo-hooks, signed with that token.

Site config (set by `ops/tenant.py hooks-credential <tenant>`, never in git):
    estavo_hooks_url    http://hooks:8000 by default
    estavo_hooks_token  this site's credential
"""

import hashlib
import hmac
import json
import re
import time

import frappe
import requests

TIMEOUT = 30
FORWARD_SKEW = 300  # seconds a forwarded event's timestamp may differ from our clock
PREFIX = re.compile(r"^([A-Z]{3,4})-")
SELF_TEST_PREFIX = "SELFTEST-"


class HooksError(Exception):
	pass


def base_url() -> str:
	return (frappe.conf.get("estavo_hooks_url") or "http://hooks:8000").rstrip("/")


def _token() -> str:
	return frappe.conf.get("estavo_hooks_token") or ""


def configured() -> bool:
	return bool(_token())


def call(method: str, path: str, body: dict | None = None) -> dict:
	token = _token()
	if not token:
		raise HooksError("This site has no estavo-hooks credential yet (ops/tenant.py hooks-credential).")
	try:
		r = requests.request(method, base_url() + path, json=body, timeout=TIMEOUT,
		                     headers={"X-Estavo-Site": frappe.local.site, "Authorization": f"Bearer {token}"})
	except requests.RequestException as e:
		raise HooksError(f"estavo-hooks unreachable: {type(e).__name__}") from None
	try:
		out = r.json()
	except ValueError:
		raise HooksError(f"estavo-hooks answered HTTP {r.status_code}") from None
	if r.status_code >= 400:
		raise HooksError(str(out.get("error") if isinstance(out, dict) else out)[:300])
	return out


def call_bytes(path: str) -> bytes:
	"""GET a document (a PDF) from estavo-hooks."""
	token = _token()
	if not token:
		raise HooksError("This site has no estavo-hooks credential yet (ops/tenant.py hooks-credential).")
	try:
		r = requests.get(base_url() + path, timeout=TIMEOUT, headers={"X-Estavo-Site": frappe.local.site, "Authorization": f"Bearer {token}"})
	except requests.RequestException as e:
		raise HooksError(f"estavo-hooks unreachable: {type(e).__name__}") from None
	if r.status_code >= 400:
		raise HooksError("that document is not available")
	return r.content


# -- our prefix -------------------------------------------------------------------------------------------------------

def own_prefix(company: str | None = None) -> str:
	"""The tenant's reference prefix: its short_code, which is the company abbreviation (spec 6)."""
	company = company or frappe.db.get_single_value("Global Defaults", "default_company") or (frappe.get_all("Company", pluck="name", limit=1) or [None])[0]
	abbr = frappe.db.get_value("Company", company, "abbr") if company else None
	return (abbr or "EST").upper()


def is_own_reference(reference: str) -> bool:
	m = PREFIX.match(reference or "")
	return bool(m) and m.group(1) in {(a or "").upper() for a in frappe.get_all("Company", pluck="abbr")}


# -- events forwarded by estavo-hooks ---------------------------------------------------------------------------------

ENVIRONMENTS = {"test": "sandbox", "live": "live"}  # estavo-hooks' Paystack environment -> the gateway account's environment


def signature_ok(raw: bytes, ts: str, sig: str, now: float | None = None, env: str = "test") -> bool:
	"""estavo-hooks signs timestamp, environment and body (spec 6, phase 3b), so the environment cannot be altered."""
	token = _token()
	if not token or not ts or not sig or env not in ENVIRONMENTS:
		return False
	try:
		if abs((now or time.time()) - int(ts)) > FORWARD_SKEW:
			return False
	except ValueError:
		return False
	expected = hmac.new(token.encode(), f"{ts}.{env}.".encode() + raw, hashlib.sha256).hexdigest()
	return hmac.compare_digest(expected, sig.strip().lower())


@frappe.whitelist(allow_guest=True, methods=["POST"])
def event():
	"""POST /api/method/estate_ops.payments.hooks_client.event, from estavo-hooks only (signed with this site's token).
	A foreign prefix is logged and answered 200 (spec 6); anything unsigned is a 404."""
	raw = frappe.request.get_data() or b""
	status, detail = handle_event(raw, frappe.get_request_header("X-Estavo-Timestamp") or "",
	                              frappe.get_request_header("X-Estavo-Signature") or "",
	                              env=frappe.get_request_header("X-Estavo-Environment") or "test")
	frappe.local.response["http_status_code"] = status
	return {"status": "ok" if status < 400 else "error", "detail": detail}


def handle_event(raw: bytes, ts: str, sig: str, env: str = "test") -> tuple:
	from estate_ops.payments import paystack, processing

	if not signature_ok(raw, ts, sig, env=env):
		return 404, "not found"
	try:
		payload = json.loads(raw.decode("utf-8"))
	except Exception:
		return 400, "bad payload"
	if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
		return 400, "bad payload"
	text = raw.decode("utf-8", "replace")
	reference = str(payload["data"].get("reference") or "")
	meta = payload["data"].get("metadata") if isinstance(payload["data"].get("metadata"), dict) else {}
	if reference.startswith(SELF_TEST_PREFIX) or meta.get("estavo_self_test"):
		return 200, "self-test, ignored"  # the "Test Paystack" self-test never posts anything (estavo-hooks stops it first)
	event_type = str(payload.get("event") or "")[:60]
	if reference and PREFIX.match(reference) and not is_own_reference(reference):
		processing.record_rejection(reference, text, "foreign reference prefix (another tenant's payment)", "estavo-hooks", False)
		return 200, "foreign prefix, logged"
	issuer = frappe.db.get_value("Gateway Transaction", {"our_ref": reference}, "gateway_account") if reference else None
	wanted = ENVIRONMENTS[env]
	if issuer:
		account = frappe.get_doc("Estate Payment Gateway", issuer)
		if account.environment != wanted:  # a test event never posts on a live account, nor the reverse (spec 6, phase 3b)
			processing.record_rejection(reference, text, f"environment mismatch: a {env} event for a {account.environment} payment", "estavo-hooks", False)
			return 200, "environment mismatch, logged"
		accounts = [account]
	else:
		accounts = [a for a in paystack.paystack_accounts() if a.environment == wanted]
	if not accounts:
		processing.record_rejection(reference, text, f"no {wanted} Paystack gateway account on this site", "estavo-hooks", False)
		return 200, "no gateway account"
	return paystack._accept(accounts[0], payload, text, event_type, reference, "estavo-hooks", "estavo-hooks", "estavo-hooks")


def install_token():
	"""bench execute: copy this site's estavo-hooks credential from the file ops/tenant.py wrote
	(/run/estavo-secrets/<site>.hooks-token, mounted read-only in the backend) into site_config. Never printed."""
	import os

	from frappe.installer import update_site_config

	path = f"/run/estavo-secrets/{frappe.local.site}.hooks-token"
	if not os.path.exists(path):
		frappe.throw(f"no credential file for {frappe.local.site}")
	with open(path) as f:
		token = f.read().strip()
	if len(token) < 32:
		frappe.throw("the credential file is too short")
	update_site_config("estavo_hooks_token", token)
	print("estavo-hooks credential installed")
