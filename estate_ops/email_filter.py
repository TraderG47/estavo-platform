"""Placeholder resident emails must never receive mail.

Residents without a real address get a placeholder User/Contact email
(``<customer>@residents.invalid`` -- see portal/website_users.py), flagged
``User.is_placeholder_email``. Such an address is undeliverable at best and
at worst a real domain someone else owns, so nothing may be queued for it.

Three layers:

1. ``install()`` wraps ``QueueBuilder.final_recipients/final_cc/final_bcc``
   (the single choke point behind ``frappe.sendmail``). Placeholder
   recipients are dropped *before* an Email Queue row exists, and if nothing
   is left no row is created at all.
2. ``strip_placeholder_recipients`` (``Email Queue`` ``before_insert`` doc
   event) is the safety net for code that calls ``EmailQueue.new`` directly.
3. ``get_contact_list`` replaces the email "To"/"Cc" autocomplete so
   placeholder addresses are never suggested.

Every address dropped is logged to ``logs/estate_ops_email.log``.
"""

import logging
from email.utils import parseaddr

import frappe

# residents.example since 1b: this Frappe refuses a User on the reserved .invalid domain outside tests. The old domain is
# still recognised (users made before), and estavo.example is the Master user's, which is never mailed either.
PLACEHOLDER_DOMAINS = ("residents.example", "residents.invalid", "estavo.example")
_PATCHED = "_estate_ops_placeholder_filter"


def _logger():
	# frappe.logger() defaults to ERROR level unless developer_mode is on, which
	# would silently discard these INFO lines -- set the level explicitly.
	logger = frappe.logger("estate_ops_email", allow_site=True, file_count=5)
	logger.setLevel(logging.INFO)
	return logger


def is_placeholder_email(address) -> bool:
	"""True for ``*@residents.invalid`` (any case, optional display name) and
	for any address belonging to a User flagged ``is_placeholder_email``
	(covers estates that configured their own ``resident_email_domain``)."""
	email = (parseaddr(address or "")[1] or str(address or "")).strip().lower()
	if not email:
		return False
	if any(email.endswith("@" + d) for d in PLACEHOLDER_DOMAINS):
		return True
	try:
		return bool(frappe.db.get_value("User", email, "is_placeholder_email"))
	except Exception:
		return False


def drop_placeholders(addresses, context: str = "") -> list:
	kept, dropped = [], []
	for a in addresses or []:
		(dropped if is_placeholder_email(a) else kept).append(a)
	if dropped:
		_logger().info(
			"dropped placeholder recipient(s) %s%s", ", ".join(dropped), f" [{context}]" if context else ""
		)
	return kept


# -- layer 1: QueueBuilder choke point ---------------------------------------


def install():
	"""Idempotently wrap QueueBuilder. Called from ``estate_ops/__init__``;
	must never raise (an import problem here must not take the app down)."""
	try:
		from frappe.email.doctype.email_queue.email_queue import QueueBuilder
	except Exception:
		return
	if getattr(QueueBuilder, _PATCHED, False):
		return

	for name in ("final_recipients", "final_cc", "final_bcc"):
		original = getattr(QueueBuilder, name, None)
		if original is None:
			continue

		def wrapper(self, _original=original, _name=name):
			# Frappe v16 already leaves out every *.invalid address, so check the raw list for what to log
			raw = list(getattr(self, _name.replace("final_", "")) or [])
			drop_placeholders(raw, context=f"{_name}: {getattr(self, 'subject', '')}")
			return [a for a in _original(self) if not is_placeholder_email(a)]

		wrapper.__name__ = name
		setattr(QueueBuilder, name, wrapper)
	setattr(QueueBuilder, _PATCHED, True)


# -- layer 2: Email Queue doc event ------------------------------------------


def strip_placeholder_recipients(doc, method=None):
	rows = [r for r in doc.get("recipients") or [] if is_placeholder_email(r.recipient)]
	if not rows:
		return
	_logger().info(
		"dropped placeholder recipient(s) %s [Email Queue before_insert: %s]",
		", ".join(r.recipient for r in rows),
		doc.get("subject") or "",
	)
	doc.set("recipients", [r for r in doc.recipients if r not in rows])


# -- layer 3: To-field autocomplete ------------------------------------------


@frappe.whitelist()
def get_contact_list(txt: str, page_length: int = 20, extra_filters: str | None = None) -> list[dict]:
	"""Drop-in for ``frappe.email.get_contact_list`` (see ``override_whitelisted_methods``)
	that never suggests placeholder addresses."""
	from frappe.email import get_contact_list as core_get_contact_list

	filters = list(frappe.parse_json(extra_filters)) if extra_filters else []
	for domain in PLACEHOLDER_DOMAINS:
		filters.append(["Contact Email", "email_id", "not like", f"%@{domain}"])
	results = core_get_contact_list(txt, page_length, frappe.as_json(filters))
	return [r for r in results if not is_placeholder_email(r.get("value"))]
