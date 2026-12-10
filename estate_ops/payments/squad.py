"""Squad Dynamic Virtual Accounts (DVA): the adapter and the webhook endpoint.

Ported from the v1 UISP plugin (reference/squad-v1/lib.php: wsp_squad_*):
* base URLs: sandbox https://sandbox-api-d.squadco.com, live https://api-d.squadco.com;
  `Authorization: Bearer <secret key>`.
* amounts to Squad are kobo integers; an empty POST body is `{}`, never `[]`; 30 s timeout.
* webhook header `x-squad-encrypted-body` is HMAC-SHA512, keyed with the secret key, over the
  JSON of exactly three fields {transaction_reference, amount_received, merchant_reference}
  in that order, unescaped slashes (this corrects spec §9: the DVA signature is NOT over the
  raw body). Compared in constant time and case-insensitively.
* `merchant_reference` in the webhook is our `transaction_ref`; `amount_received` is naira (a string). The real sandbox
  webhook (docs/squad-sandbox-payloads.md) also has `transaction_reference` (Squad's REF... id), `sender_name` and
  `date` (UTC); it has no sender bank.
Mock mode returns a fake DVA and never touches the network."""

import hashlib
import hmac
import json
import time
import zlib
from datetime import timedelta
from decimal import Decimal, InvalidOperation

import frappe
import requests
from frappe.utils import add_to_date, now_datetime

from estate_ops.payments.providers import GatewayAdapter, GatewayError

SANDBOX_URL = "https://sandbox-api-d.squadco.com"
LIVE_URL = "https://api-d.squadco.com"
TIMEOUT = 30
SIGNATURE_HEADER = "x-squad-encrypted-body"
MOCK_WEBHOOK_LOGS: list = []  # tests: Squad's webhook error log, [{"transaction_ref": "REF...", "payload": {...}}]
MOCK_DELETED_LOGS: list = []  # tests: the transaction_refs the job asked Squad to delete
MOCK_QUERY_RESULTS: dict = {}  # tests: {reference: [{"status": "SUCCESS", ...}]}


def base_url(environment: str) -> str:
	return LIVE_URL if environment == "live" else SANDBOX_URL


def _php_string(value) -> str:
	"""(string)$v as v1's PHP does for the three signed fields."""
	if value is None:
		return ""
	if isinstance(value, bool):
		return "1" if value else ""
	if isinstance(value, float) and value.is_integer():
		return str(int(value))
	return str(value)


def signature_for(payload: dict, secret: str) -> str:
	"""The signature Squad sends for this payload (also used to sign mock test webhooks)."""
	signed = {
		"transaction_reference": _php_string(payload.get("transaction_reference")),
		"amount_received": _php_string(payload.get("amount_received")),
		"merchant_reference": _php_string(payload.get("merchant_reference")),
	}
	body = json.dumps(signed, separators=(",", ":"), ensure_ascii=True)  # PHP json_encode + JSON_UNESCAPED_SLASHES
	return hmac.new(secret.encode(), body.encode(), hashlib.sha512).hexdigest()


class SquadAdapter(GatewayAdapter):
	def __init__(self, account):
		self.account = account
		self.environment = account.environment
		self.mock = bool(account.mock_mode)

	def secret(self) -> str:
		return self.account.get_password("secret_key", raise_exception=False) or ""

	# -- raw HTTP ------------------------------------------------------------
	def _request(self, method: str, path: str, body: dict | None = None) -> dict:
		secret = self.secret()
		if not secret:
			raise GatewayError("This gateway account has no secret key.")
		headers = {"Authorization": f"Bearer {secret}", "Content-Type": "application/json"}
		data = None
		if method == "POST":
			data = "{}" if not body else json.dumps(body, separators=(",", ":"))  # never "[]"
		try:
			response = requests.request(method, base_url(self.environment) + path, headers=headers, data=data, timeout=TIMEOUT)
			decoded = response.json()
		except requests.RequestException as e:
			raise GatewayError(f"Squad request failed: {type(e).__name__}") from None
		except ValueError:
			raise GatewayError("Squad returned something that is not JSON.") from None
		if not isinstance(decoded, dict):
			raise GatewayError("Squad returned an unexpected response.")
		return decoded

	# -- the interface -------------------------------------------------------
	def create_transfer_session(self, amount_kobo: int, duration_seconds: int, reference: str, email: str, metadata: dict | None = None) -> dict:
		if self.mock:
			return {
				"account_number": "9000" + str(abs(zlib.crc32(reference.encode())))[:6].zfill(6),
				"account_name": "KINGSBAY ESTATE (MOCK)",
				"bank": "GTBank (Mock, no Squad call)",
				"expected_amount": f"{Decimal(amount_kobo) / 100:.2f}",
				"expires_at": (now_datetime() + timedelta(seconds=duration_seconds)).isoformat(),
			}
		out = self._request(
			"POST", "/virtual-account/initiate-dynamic-virtual-account",
			{"amount": int(amount_kobo), "duration": int(duration_seconds), "transaction_ref": reference, "email": email},
		)
		if out.get("success") is not True or not isinstance(out.get("data"), dict):
			raise GatewayError("Squad could not issue a transfer account: " + str(out.get("message") or "unknown error")[:200])
		return out["data"]

	def create_pool_account(self) -> dict:
		"""One call to POST /virtual-account/create-dynamic-virtual-account (body {}, as v1: never []).
		Returns {ok, status, message}; a transport failure raises GatewayError."""
		if self.mock:
			return {"ok": True, "status": 200, "message": "mock: no call made to Squad"}
		out = self._request("POST", "/virtual-account/create-dynamic-virtual-account")
		status = out.get("status")
		return {"ok": out.get("success") is True and status == 200, "status": status, "message": str(out.get("message") or "")[:200]}

	def query_pool_count(self) -> int | None:
		"""Best effort, as v1: Squad documents no endpoint that lists or counts pool accounts, so try the most
		plausible candidates and say None ("unknown") when none answers usefully."""
		if self.mock:
			return None
		for path in ("/virtual-account", "/virtual-account/list"):
			try:
				data = self._request("GET", path).get("data")
			except GatewayError:
				continue
			if isinstance(data, dict):
				if isinstance(data.get("count"), int):
					return data["count"]
				if isinstance(data.get("rows"), list):
					return len(data["rows"])
			elif isinstance(data, list) and data:
				return len(data)
		return None

	def verify_webhook(self, payload: dict, signature: str) -> bool:
		secret = self.secret()
		if not secret or not signature:
			return False
		return hmac.compare_digest(signature_for(payload, secret).lower(), (signature or "").strip().lower())

	def parse_webhook(self, payload: dict) -> dict:
		return {
			"reference": _php_string(payload.get("merchant_reference")),
			"gateway_ref": _php_string(payload.get("transaction_reference")) or None,
			"status": _php_string(payload.get("transaction_status") or "UNKNOWN").upper(),
			"amount": _decimal(payload.get("amount_received")),
			"sender_name": _php_string(payload.get("sender_name")) or None,
			"sender_bank": _php_string(payload.get("sender_bank") or payload.get("bank_name")) or None,  # the real sandbox webhook carries no sender bank
			"paid_at": _local_time(payload.get("date")),  # UTC ISO ("2026-11-12T10:18:12.027Z") as the estate's local time
		}

	LOG_PAGE_SIZE = 100
	LOG_MAX_PAGES = 100  # 10,000 entries; if the log is longer than that the adapter says so (log_truncated) instead of silently stopping

	def webhook_logs(self) -> list:
		"""Squad's webhook error log (webhooks it could not deliver, or that we did not answer 200): GET
		/virtual-account/webhook/logs?page&perPage. Each entry: {squad_ref (the row's transaction_ref), id, payload}. Pages until a short page."""
		if self.mock:
			return [{"squad_ref": r.get("transaction_ref"), "id": r.get("id"), "payload": dict(r.get("payload") or {})} for r in MOCK_WEBHOOK_LOGS]
		entries = []
		self.log_truncated = False
		for page in range(1, self.LOG_MAX_PAGES + 1):
			out = self._request("GET", f"/virtual-account/webhook/logs?page={page}&perPage={self.LOG_PAGE_SIZE}")
			if out.get("success") is not True:
				raise GatewayError("Squad's webhook log could not be read: " + str(out.get("message") or out.get("status"))[:150])
			rows = (out.get("data") or {}).get("rows") or []
			for r in rows:
				if isinstance(r, dict) and r.get("transaction_ref"):
					payload = r.get("payload")
					if isinstance(payload, str):
						try:
							payload = json.loads(payload)
						except ValueError:
							payload = {}
					entries.append({"squad_ref": str(r["transaction_ref"]), "id": r.get("id"), "payload": payload if isinstance(payload, dict) else {}})
			if len(rows) < self.LOG_PAGE_SIZE:
				break
			if page == self.LOG_MAX_PAGES:
				self.log_truncated = True  # the last page we are allowed to read was still full: there is more
		return entries

	def delete_webhook_log(self, squad_ref: str) -> bool:
		"""DELETE /virtual-account/webhook/logs/:transaction_ref (the log entry's own transaction_ref). True when Squad says it is gone."""
		if self.mock:
			MOCK_DELETED_LOGS.append(squad_ref)
			MOCK_WEBHOOK_LOGS[:] = [r for r in MOCK_WEBHOOK_LOGS if r.get("transaction_ref") != squad_ref]
			return True
		out = self._request("DELETE", "/virtual-account/webhook/logs/" + requests.utils.quote(squad_ref, safe=""))
		return out.get("success") is True

	def query_reference(self, reference: str) -> list:
		"""Squad's own record of this reference (source of truth for missed webhooks)."""
		if self.mock:
			return [{"reference": reference, **row} for row in MOCK_QUERY_RESULTS.get(reference, [])]  # like Squad: the row carries the reference we asked about
		out = self._request("GET", "/virtual-account/get-dynamic-virtual-account-transactions/" + requests.utils.quote(reference, safe=""))
		rows = (out.get("data") or {}).get("rows") or []
		return [
			{
				"status": str(r.get("transaction_status") or "").upper(),
				# the real rows' transaction_reference is OUR reference (the one we sent), never Squad's own REF... id
				"gateway_ref": None,
				"reference": str(r.get("transaction_reference") or r.get("merchant_reference") or "").strip() or None,  # what Squad says this row is for
				"paid_at": _local_time(r.get("created_at")),
				"amount": _decimal(r.get("transaction_amount") or r.get("amount_received") or r.get("amount")) if (r.get("transaction_amount") or r.get("amount_received") or r.get("amount")) else None,
				"sender_name": r.get("sender_name"),
			}
			for r in rows
			if isinstance(r, dict)
		]

	def test_connection(self) -> str:
		"""One harmless authenticated GET (a reference that does not exist). Returns a message."""
		if self.mock:
			return "Mock mode is on: no call was made to Squad."
		out = self._request("GET", "/virtual-account/get-dynamic-virtual-account-transactions/KBE-CONNECTION-TEST-" + str(int(time.time())))
		if out.get("status") == 401 or out.get("success") is False and "unauthor" in str(out.get("message", "")).lower():
			raise GatewayError("Squad rejected the key: " + str(out.get("message"))[:150])
		return "OK: Squad accepted the key (" + self.environment + ")."


def _local_time(value):
	"""Squad's ISO time (UTC, "Z") as a naive datetime in the system time zone; None if it cannot be read."""
	if not value:
		return None
	try:
		from dateutil import parser as dateparser
		from dateutil import tz
		from frappe.utils import get_system_timezone

		parsed = dateparser.parse(str(value))
		if parsed.tzinfo is not None:
			parsed = parsed.astimezone(tz.gettz(get_system_timezone())).replace(tzinfo=None)
		return parsed
	except Exception:
		return None


def _decimal(value) -> Decimal | None:
	try:
		return Decimal(str(value).replace(",", "")) if value not in (None, "") else None
	except InvalidOperation:
		return None


# -- the endpoint ---------------------------------------------------------------

@frappe.whitelist(allow_guest=True, methods=["POST"])
def webhook(account: str | None = None):
	"""POST /api/method/estate_ops.payments.squad.webhook

	The one permanent URL, the same for the sandbox and the live Squad account: it carries no account name.
	Which account's key verifies a payment is decided from the payment's own session, never from the URL
	(a stray `?account=` is still accepted and ignored).

	A smoke test from this server marks itself with the header `X-Estate-Smoke-Test: 1`. The mark is honoured only
	when the request really comes from this machine (loopback), so nobody outside can use it to hide a flood."""
	from estate_ops.payments import processing

	ip = processing.client_ip_of_request()
	marked = bool(frappe.get_request_header(processing.SMOKE_TEST_HEADER))
	is_test = marked and ip in processing.LOOPBACK
	status, detail = processing.handle_webhook(frappe.request.get_data() or b"", frappe.get_request_header(SIGNATURE_HEADER) or "", account, ip, is_test)
	frappe.local.response["http_status_code"] = status
	return {"status": "ok" if status < 400 else "error", "detail": detail}
