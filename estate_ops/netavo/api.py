"""NETAVO release 1: the adapter to the NETAVO Open API v1.0.1 (docs/api/netavo-open-api-v1.0.1.yaml, frozen). One class, `Client`, and two transports: `HttpTransport` for a real
NETAVO (never used by a test) and whatever object has `request(method, path, headers=None, body=None, query=None)` returning something with `.status`, `.body` (the mock does).

* The token is the OAuth2 client-credentials token, kept in the cache until shortly before it expires; one 401 `token_expired` or `token_invalid` refreshes it once.
* Every call is written to the append-only **ISP Call Log** (who, what, the idempotency key, dry run, status, NETAVO's problem code), with the secret and tokens never in it.
* A non-2xx answer is a `NetavoError` carrying NETAVO's problem `code`; a network failure or a 5xx is `retryable`, a 4xx never is.
* The connection (base URL, client id, secret, sandbox or live) is Flexsource's, set by `ops/tenant.py netavo-connect` into the site's own configuration, never in a document."""
import json
import time

import frappe

PREFIX = "/api/netavo/v1"
SECRET_WORDS = ("client_secret", "access_token", "authorization", "secret")


class NetavoError(Exception):
	def __init__(self, status: int, code: str = "", detail: str = ""):
		super().__init__(f"{status} {code} {detail}".strip())
		self.status, self.code, self.detail = status, code, detail

	@property
	def retryable(self) -> bool:
		return self.status == 0 or self.status >= 500 or self.status == 429


class HttpTransport:
	"""A real NETAVO over HTTPS. Not used by any test."""

	def __init__(self, base_url: str, timeout: int = 20):
		self.base, self.timeout = base_url.rstrip("/"), timeout

	def request(self, method, path, headers=None, body=None, query=None):
		import requests

		class R:
			pass

		out = R()
		try:
			if path.endswith("/oauth/token"):
				r = requests.request(method, self.base + path, data=body, headers=headers, timeout=self.timeout)
			else:
				r = requests.request(method, self.base + path, params=query, json=body, headers=headers, timeout=self.timeout)
			out.status = r.status_code
			try:
				out.body = r.json()
			except ValueError:
				out.body = None
		except requests.RequestException as e:
			out.status, out.body = 0, {"code": "network", "detail": e.__class__.__name__}
		return out


def clean(value):
	"""A copy of a request or response with every secret-looking value replaced, for the call log."""
	if isinstance(value, dict):
		return {k: ("…" if any(w in str(k).lower() for w in SECRET_WORDS) else clean(v)) for k, v in value.items()}
	if isinstance(value, list):
		return [clean(v) for v in value]
	return value


class Client:
	def __init__(self, transport, client_id: str, secret: str, company: str | None = None, scopes: str = "", cache_key: str = ""):
		self.transport, self.client_id, self._secret, self.company, self.scopes = transport, client_id, secret, company, scopes
		self.cache_key = cache_key or f"netavo_token:{client_id}"

	# -- token --------------------------------------------------------------------------------------------------------------------------
	def _token(self, force: bool = False) -> str:
		if not force:
			cached = frappe.cache.get_value(self.cache_key)
			if cached:
				return cached
		form = {"grant_type": "client_credentials", "client_id": self.client_id, "client_secret": self._secret, **({"scope": self.scopes} if self.scopes else {})}
		r = self.transport.request("POST", PREFIX + "/oauth/token", headers={"Content-Type": "application/x-www-form-urlencoded"}, body=form)
		self._log("POST", "/oauth/token", None, None, None, r.status, (r.body or {}).get("code") or (r.body or {}).get("error") or "", clean(form), clean(r.body))
		if r.status != 200 or not (r.body or {}).get("access_token"):
			raise NetavoError(r.status, (r.body or {}).get("code") or (r.body or {}).get("error") or "token", (r.body or {}).get("error_description") or "")
		ttl = max(int((r.body or {}).get("expires_in", 3600)) - 120, 60)
		frappe.cache.set_value(self.cache_key, r.body["access_token"], expires_in_sec=ttl)
		return r.body["access_token"]

	# -- one call -----------------------------------------------------------------------------------------------------------------------
	def call(self, method: str, path: str, *, query=None, body=None, key: str | None = None, requested_by: str = "", reference: str = "", dry_run: bool = False) -> dict:
		for attempt in (1, 2):
			headers = {"Authorization": f"Bearer {self._token(force=attempt == 2)}", **({"Idempotency-Key": key} if key else {})}
			r = self.transport.request(method, PREFIX + path, headers=headers, body=body, query=query)
			code = (r.body or {}).get("code") if isinstance(r.body, dict) else ""
			self._log(method, path, requested_by, reference, key, r.status, code or "", clean(body), clean(r.body), dry_run)
			if r.status == 401 and attempt == 1:
				frappe.cache.delete_value(self.cache_key)
				continue
			break
		if not 200 <= r.status < 300:
			raise NetavoError(r.status, code or "", (r.body or {}).get("detail", "") if isinstance(r.body, dict) else "")
		return r.body

	def _log(self, method, path, requested_by, reference, key, status, code, request, response, dry_run=False):
		try:
			frappe.get_doc({"doctype": "ISP Call Log", "company": self.company, "at": frappe.utils.now_datetime(), "method": method, "endpoint": path, "requested_by": requested_by or "", "client_reference": reference or "",
			                "idempotency_key": key or "", "dry_run": 1 if dry_run else 0, "status": int(status), "problem_code": code or "",
			                "request": json.dumps(request, default=str)[:4000] if request else "", "response": json.dumps(response, default=str)[:4000] if response else ""}).insert(ignore_permissions=True)
		except Exception:
			frappe.log_error(title="NETAVO call log could not be written", message=f"{method} {path} {status}")

	# -- the calls release 1 makes ----------------------------------------------------------------------------------------------------
	def lookup(self, **identifier) -> dict:
		return self.call("GET", "/services/lookup", query=identifier)

	def service(self, service_id: str) -> dict:
		return self.call("GET", f"/services/{service_id}")

	def holds_of(self, service_id: str) -> dict:
		return self.call("GET", f"/services/{service_id}/holds")

	def place_hold(self, service_id: str, body: dict, key: str, requested_by: str) -> dict:
		return self.call("POST", f"/services/{service_id}/holds", body=body, key=key, requested_by=requested_by, reference=body.get("client_reference", ""), dry_run=bool(body.get("dry_run")))

	def release_hold(self, hold_id: str, body: dict, key: str, requested_by: str) -> dict:
		return self.call("POST", f"/holds/{hold_id}/release", body=body, key=key, requested_by=requested_by)

	def release_by_reference(self, reference: str, body: dict, key: str, requested_by: str) -> dict:
		return self.call("POST", "/holds/release-by-reference", body={**body, "client_reference": reference}, key=key, requested_by=requested_by, reference=reference)


# -- the connection of this site -----------------------------------------------------------------------------------------------------------------
def connection() -> dict | None:
	"""The connection Flexsource set on this site, or None. Never printed."""
	conf = frappe.conf
	if not (conf.get("netavo_base_url") and conf.get("netavo_client_id") and conf.get("netavo_client_secret")):
		return None
	return {"base_url": conf["netavo_base_url"], "client_id": conf["netavo_client_id"], "secret": conf["netavo_client_secret"], "mode": conf.get("netavo_mode") or "sandbox",
	        "scopes": conf.get("netavo_scopes") or ""}


def client_for(company: str | None = None) -> Client:
	"""The adapter for this site (tests replace this function with one that returns a Client on the mock)."""
	c = connection()
	if not c:
		raise NetavoError(0, "not_connected", "Flexsource has not connected this estate to NETAVO yet")
	return Client(HttpTransport(c["base_url"]), c["client_id"], c["secret"], company=company, scopes=c["scopes"], cache_key=f"netavo_token:{frappe.local.site}:{c['client_id']}")
