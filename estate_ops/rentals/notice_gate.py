"""Rent module R4c: evidence that a notice was opened by the person it is for (spec 17.6; Gabriel 30 Dec).

A plain GET of a personal link records NOTHING: a mail filter or link scanner follows links, and that must never count as delivery. The page shows only a "View my notice" button.
The opening is recorded when the renter then either **is signed in to the portal as one of the lease's renters**, or **confirms a 6-digit code** sent to the e-mail on record
(the seam `deliver` is where the phone channel joins when the rental templates are approved, Q12). Only then does the page show the notice and take an answer; the browser holds a
signed cookie as proof. Any notice type that opens through a personal link uses this module on a document with the fields `opened_on`, `open_count`, `confirmed_via`,
`otp_hash`, `otp_expires`, `otp_tries`."""
import hashlib
import hmac
import re
import secrets

import frappe
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime

CODE_MINUTES, CODE_TRIES, COOKIE_SECONDS = 10, 5, 86400


def _hash(doc, code: str) -> str:
	return hashlib.sha256(f"{doc.doctype}|{doc.name}|{code}".encode()).hexdigest()


def cookie_name(doc) -> str:
	return "nt_" + hashlib.sha256(f"{doc.doctype}|{doc.name}".encode()).hexdigest()[:10]


def proof(doc) -> str:
	from frappe.utils.password import get_encryption_key

	return hmac.new(get_encryption_key().encode(), f"proof|{doc.doctype}|{doc.name}|{doc.opened_on}".encode(), hashlib.sha256).hexdigest()[:40]


def read_cookie(doc):
	request = getattr(frappe.local, "request", None)
	return request.cookies.get(cookie_name(doc)) if request is not None else None


def has_proof(doc) -> bool:
	"""This browser has already confirmed the opening (the notice may be shown and answered)."""
	value = read_cookie(doc)
	return bool(doc.opened_on and value and hmac.compare_digest(value, proof(doc)))


def give_proof(doc):
	manager = getattr(frappe.local, "cookie_manager", None)
	if manager is not None:
		request = getattr(frappe.local, "request", None)  # absent outside a web request (tests, bench execute)
		manager.set_cookie(cookie_name(doc), proof(doc), max_age=COOKIE_SECONDS, httponly=True, samesite="Lax", secure=bool(request is not None and request.scheme == "https"))


def code_asked(doc) -> bool:
	return bool(doc.otp_hash and doc.otp_expires and get_datetime(doc.otp_expires) >= now_datetime())


def send_code(doc, deliver):
	"""A new code (single use, 10 minutes, 5 tries); `deliver(code)` sends it. Rate limited per notice."""
	from estate_ops.whatsapp.ratelimit import check_rate_limit

	if not check_rate_limit(f"notice-code:{doc.doctype}:{doc.name}", limit=5, window_seconds=3600):
		frappe.throw(_("Too many codes asked for. Try again in an hour."))
	code = f"{secrets.randbelow(10**6):06d}"
	doc.db_set({"otp_hash": _hash(doc, code), "otp_expires": add_to_date(now_datetime(), minutes=CODE_MINUTES), "otp_tries": 0})
	deliver(code)


def verify(doc, code: str):
	if not code_asked(doc):
		frappe.throw(_("That code has run out. Ask for a new one."))
	if int(doc.otp_tries or 0) >= CODE_TRIES:
		frappe.throw(_("Too many wrong codes. Ask for a new one."))
	if not secrets.compare_digest(doc.otp_hash, _hash(doc, re.sub(r"\D", "", code or ""))):
		doc.db_set("otp_tries", int(doc.otp_tries or 0) + 1)
		frappe.db.commit()  # the count must survive the refusal
		frappe.throw(_("That code is not right."))
	doc.db_set({"otp_hash": None, "otp_expires": None, "otp_tries": 0})  # single use


def confirm_opening(doc, via: str) -> bool:
	"""Record that the person opened the notice (the first time is the evidence; every confirmed viewing is counted). True when this was the first."""
	first = not doc.opened_on
	doc.db_set({"open_count": int(doc.open_count or 0) + 1, **({"opened_on": now_datetime(), "confirmed_via": via} if first else {})}, update_modified=False)
	doc.reload()
	return first


def masked(email: str) -> str:
	name, _at, host = (email or "").partition("@")
	return f"{name[:1]}***@{host}" if host else ""
