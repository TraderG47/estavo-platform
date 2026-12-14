"""Secrets are never stored in clear (browser addendum §6). One function, applied before anything is
written to a log: gate keys, LOGIN and set-password keys, short login, pay, issue and announcement links. A log
keeps the last 4 characters. What is sent to the person is never changed."""

import re

import frappe

_GATE_KEY = re.compile(r"(?<![0-9A-Fa-f])(ESTAVO-GATEKEY:)?([0-9A-Fa-f]{64})(?![0-9A-Fa-f])")
_LINK = re.compile(r"(/(?:p|i|n|l)/)([A-Za-z0-9_=\-]+(?:\.[A-Za-z0-9_=\-]+)*)")
_KEY_PARAM = re.compile(r"((?:[?&]|&amp;)key=)([^\s\"'<>&#\\]+?)(?=[.,;:)\]]*(?:[\s\"'<>&#\\]|$))")


def _tail(secret: str) -> str:
	if secret.startswith("…"):
		return secret  # redacted already: a second pass changes nothing
	return f"…{secret[-4:]}" if len(secret) > 8 else "…"


def redact(text):
	"""`text` with every secret cut to its last 4 characters. Anything that is not a string is returned as is."""
	if not isinstance(text, str) or not text:
		return text
	text = _GATE_KEY.sub(lambda m: (m.group(1) or "") + _tail(m.group(2)), text)
	text = _LINK.sub(lambda m: m.group(1) + _tail(m.group(2)) if len(m.group(2)) > 8 else m.group(0), text)
	return _KEY_PARAM.sub(lambda m: m.group(1) + _tail(m.group(2)), text)


def has_secret(text) -> bool:
	return isinstance(text, str) and redact(text) != text


# doctype -> the fields that may carry one. Hooked on "validate" (hooks.py), so deferred and direct inserts both pass.
LOG_FIELDS = {
	"WhatsApp Message Log": ("message_body", "reply_body"),
	"Estate Notification Log": ("detail",),
	"WhatsApp Status Event": ("raw_event", "error_title", "error_message", "error_details"),
	"Gateway Event": None,  # None: every text field
	"Error Log": ("error", "method", "metadata"),
	"Web Page View": ("path", "referrer"),
	"Activity Log": ("subject", "content"),
	"Access Log": ("page", "filters", "method", "columns"),
	"Route History": ("route",),
}


def redact_doc(doc, method=None):
	fields = LOG_FIELDS.get(doc.doctype)
	for field in fields or [f.fieldname for f in doc.meta.fields if f.fieldtype in ("Data", "Small Text", "Text", "Long Text", "Code")]:
		value = doc.get(field)
		if has_secret(value):
			doc.set(field, redact(value))


# --- email: the queue needs the real link to send it; the stored copy is cleared afterwards -----


def _plain_text(mime: str) -> str:
	from email import message_from_string

	try:
		parts = message_from_string(mime).walk()
		return "\n".join(p.get_payload(decode=True).decode("utf-8", "replace") for p in parts if p.get_content_maintype() == "text")
	except Exception:
		return mime


def flag_email(doc, method=None):
	"""Email Queue before_insert: Frappe's own "redact after send" for any email carrying a secret."""
	if doc.message and has_secret(_plain_text(doc.message)):
		doc.redact_message_after_send = 1


def scrub_sent_email():
	"""Every few minutes: Communications (desk emails) and emails that finally failed keep no secret. Only rows created
	since this release (R-07: older entries are left as they are)."""
	since = frappe.db.get_default("estate_redaction_since")
	if not since:
		return
	settled = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-10)
	for row in frappe.get_all("Communication", filters=[["creation", ">=", since], ["creation", "<", settled], ["content", "like", "%/%"]], fields=["name", "content", "subject"], limit=500, order_by="creation desc"):
		if has_secret(row.content) or has_secret(row.subject):
			frappe.db.set_value("Communication", row.name, {"content": redact(row.content), "subject": redact(row.subject)}, update_modified=False)
	old = frappe.utils.add_to_date(frappe.utils.now_datetime(), days=-3)
	for name in frappe.get_all("Email Queue", filters=[["creation", ">=", since], ["creation", "<", old], ["status", "=", "Error"], ["redact_message_after_send", "=", 1]], pluck="name", limit=200):
		frappe.get_doc("Email Queue", name).redact_message()
