"""The Paystack API, called only from estavo-hooks with the platform's secret key. The key is never logged or returned."""

import hashlib
import hmac
import json
import urllib.parse

import requests

TIMEOUT = 20


class PaystackError(Exception):
	def __init__(self, message, status=None):
		super().__init__(message)
		self.status = status


def signature_ok(raw: bytes, header: str, secret: str) -> bool:
	"""x-paystack-signature: HMAC-SHA512 of the raw body with the secret key (spec 4.1)."""
	if not secret or not header:
		return False
	expected = hmac.new(secret.encode(), raw, hashlib.sha512).hexdigest()
	return hmac.compare_digest(expected, header.strip().lower())


class Paystack:
	def __init__(self, key_fn, base="https://api.paystack.co", session=None):
		self._key = key_fn
		self.base = base.rstrip("/")
		self.http = session or requests.Session()

	def call(self, method: str, path: str, body: dict | None = None, params: dict | None = None) -> dict:
		key = self._key()
		if not key:
			raise PaystackError("no Paystack key is installed in estavo-hooks")
		try:
			r = self.http.request(method, self.base + path, params=params, timeout=TIMEOUT,
			                      headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
			                      data=None if body is None else json.dumps(body, separators=(",", ":")))
		except requests.RequestException as e:
			raise PaystackError(f"Paystack unreachable: {type(e).__name__}") from None
		try:
			out = r.json()
		except ValueError:
			raise PaystackError(f"Paystack answered HTTP {r.status_code} without JSON", r.status_code) from None
		if r.status_code >= 400 or not isinstance(out, dict) or out.get("status") is False:
			msg = out.get("message") if isinstance(out, dict) else None
			if r.status_code in (401, 403):  # keep Paystack's reason; the IP whitelist (spec 4.1) is one possible cause
				msg = f"Paystack refused (HTTP {r.status_code}): {msg or 'no reason given'}; if the key is refused, check its IP whitelist"
			raise PaystackError(str(msg or f"HTTP {r.status_code}")[:300], r.status_code)
		return out.get("data") if "data" in out else out

	# -- the calls estavo-hooks makes -----------------------------------------------------------------------------
	def initialize(self, **body) -> dict:
		return self.call("POST", "/transaction/initialize", body)

	def create_split(self, **body) -> dict:
		"""POST /split: a split group (here one per payment: the client's flat amount to its subaccount, the rest to Flexsource)."""
		return self.call("POST", "/split", body)

	def deactivate_split(self, split_id, name: str) -> dict:
		return self.call("PUT", f"/split/{split_id}", {"name": name, "active": False})

	def charge(self, **body) -> dict:
		"""POST /charge: with `bank_transfer` it opens a one-time transfer account for the payment (Pay with Transfer)."""
		return self.call("POST", "/charge", body)

	def transactions(self, since: str, until: str = "", page: int = 1, per_page: int = 100) -> list:
		"""Successful transactions from `since` (an ISO date or time), one page. Read-only: used to find payments a restore lost."""
		params = {"status": "success", "perPage": per_page, "page": page, "from": since}
		if until:
			params["to"] = until
		data = self.call("GET", "/transaction", params=params)
		return data if isinstance(data, list) else []

	def verify(self, reference: str) -> dict:
		return self.call("GET", "/transaction/verify/" + urllib.parse.quote(reference, safe=""))

	def refund(self, reference: str, amount_kobo: int | None = None, note: str = "") -> dict:
		body = {"transaction": reference}
		if amount_kobo:
			body["amount"] = int(amount_kobo)
		if note:
			body["merchant_note"] = note[:200]
		return self.call("POST", "/refund", body)

	def banks(self) -> list:
		"""GET /bank: Nigeria's banks (name and code) for the payee box."""
		out = self.call("GET", "/bank", params={"country": "nigeria", "perPage": 200, "use_cursor": "false"})
		return out if isinstance(out, list) else []

	def resolve_account(self, account_number: str, bank_code: str) -> dict:
		"""GET /bank/resolve: the account name the bank holds for this number (before a subaccount is created)."""
		return self.call("GET", "/bank/resolve", params={"account_number": account_number, "bank_code": bank_code})

	def create_subaccount(self, business_name, settlement_bank, account_number, percentage_charge=0, **extra) -> dict:
		return self.call("POST", "/subaccount", {"business_name": business_name, "settlement_bank": settlement_bank,
		                                          "account_number": account_number, "percentage_charge": percentage_charge, **extra})

	def subaccount(self, code: str) -> dict:
		return self.call("GET", "/subaccount/" + urllib.parse.quote(code, safe=""))

	def create_customer(self, **body) -> dict:
		return self.call("POST", "/customer", body)

	def dedicated_account(self, **body) -> dict:
		return self.call("POST", "/dedicated_account", body)

	def deactivate_dedicated_account(self, paystack_id) -> dict:
		return self.call("DELETE", "/dedicated_account/" + urllib.parse.quote(str(paystack_id), safe=""))
