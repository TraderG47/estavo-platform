"""Pay-only links: https://portal.kingsbayestate.com.ng/p/<token>.

A token names one Customer and an expiry (7 days) and is signed with the site's
encryption key. It is valid for several payments until it expires. It opens the pay
page for that Customer and nothing else: it is never a session, so every other page
still needs LOGIN."""

import base64
import hashlib
import hmac
import time

import frappe

VALID_DAYS = 7
PORTAL = "https://portal.kingsbayestate.com.ng"


def _key() -> bytes:
	return (frappe.local.conf.get("encryption_key") or frappe.local.conf.get("db_name") or "estate").encode()


def _sign(payload: str) -> str:
	return base64.urlsafe_b64encode(hmac.new(_key(), payload.encode(), hashlib.sha256).digest())[:22].decode()


def make_token(customer: str, days: int = VALID_DAYS, now: float | None = None) -> str:
	expires = int((now if now is not None else time.time()) + days * 86400)
	payload = base64.urlsafe_b64encode(f"{customer}|{expires}".encode()).decode().rstrip("=")
	return f"{payload}.{_sign(payload)}"


def _open(token: str | None):
	try:
		payload, signature = (token or "").split(".")
		if not hmac.compare_digest(signature, _sign(payload)):
			return None
		customer, expires = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode().rsplit("|", 1)
		return customer, int(expires)
	except Exception:
		return None


def read_token(token: str | None, now: float | None = None):
	"""(customer, "ok") | (None, "expired") | (None, "invalid")."""
	opened = _open(token)
	if not opened:
		return None, "invalid"
	customer, expires = opened
	if (now if now is not None else time.time()) > expires:
		return None, "expired"
	if not frappe.db.exists("Customer", customer) or frappe.db.get_value("Customer", customer, "moved_out"):
		return None, "invalid"
	return customer, "ok"


def expiry_of(token: str):
	return frappe.utils.get_datetime(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(_open(token)[1])))


def pay_url(customer: str) -> str:
	return f"{frappe.utils.get_url()}/p/{make_token(customer)}"
