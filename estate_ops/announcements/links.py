"""/n/<token>: one signed token per recipient of one announcement, valid until its "Visible until" date. It opens that
announcement only and is never a session. Signed with its own key."""

import base64
import hashlib
import hmac
import time

import frappe
from frappe.utils import get_datetime

PORTAL = "https://portal.kingsbayestate.com.ng"


def _key() -> bytes:
	secret = frappe.local.conf.get("encryption_key") or frappe.local.conf.get("db_name") or "estate"
	return hashlib.sha256(f"estate-notice-link|{secret}".encode()).digest()


def _sign(payload: str) -> str:
	return base64.urlsafe_b64encode(hmac.new(_key(), payload.encode(), hashlib.sha256).digest())[:22].decode()


def make_token(recipient: str, visible_until) -> str:
	expires = int(get_datetime(f"{visible_until} 23:59:59").timestamp())
	payload = base64.urlsafe_b64encode(f"{recipient}|{expires}".encode()).decode().rstrip("=")
	return f"{payload}.{_sign(payload)}"


def read_token(token: str | None, now: float | None = None):
	"""(recipient, "ok") | (None, "expired") | (None, "invalid")."""
	try:
		payload, signature = (token or "").split(".")
		if not hmac.compare_digest(signature, _sign(payload)):
			return None, "invalid"
		recipient, expires = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode().rsplit("|", 1)
	except Exception:
		return None, "invalid"
	if (now if now is not None else time.time()) > int(expires):
		return None, "expired"
	if not frappe.db.exists("Announcement Recipient", recipient):
		return None, "invalid"
	return recipient, "ok"


def url(token: str) -> str:
	return f"{frappe.utils.get_url()}/n/{token}"
