"""Check-in notice to the code issuer (spec §4, decision 26).

Every confirmed gate entry (each ``Access Code Use`` row) sends the person who issued the code a
WhatsApp notice: visitor, masked code, gate, time and the guard who cleared it.

* Queued after the check-in is committed, so it never slows the gate and a failed send never undoes
  an entry. One notice per row; the row name is the idempotency key, and the row is locked while a
  notice is decided, so a retry or a second job can never send twice.
* Recipient: the Contact that requested the code, only while still an active, WhatsApp-verified
  occupant of that unit. Desk-issued codes have no occupant issuer and send nothing.
* Inside the 24-hour window: free text (FREE_TEXT_BODY). Otherwise one of two Utility templates: ``estavo_visitor_pass_used``
  (a Standard code, or the final use of a Special code) or ``estavo_visitor_pass_checkin`` (a Special code with uses
  left), and only once the template's name is set in Estate Settings (i.e. approved). No email fallback.
* Not held by the notifications master switch (a person sets it off and gate access is live);
  its own switch is ``notify_issuer_on_checkin``.
* Logged in the Estate Notification Log (with links to the Access Code and the use row). The row's
  ``issuer_notice_status`` follows Meta's delivery-status webhooks, never moving backwards.
"""

import frappe

from estate_ops import services
from frappe.utils import add_to_date, now_datetime

from estate_ops.access import gates, history
from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.estate_ops.doctype.unit.unit import is_active_row
from estate_ops.whatsapp import client, optin
from estate_ops.whatsapp.notify import clean, in_session_window, is_former, template_name, wa_id

KEY = "code_checkin"
MAX_RETRIES = 3
BACKOFF_MINUTES = (1, 5, 15)  # wait before retry 1, 2, 3 (only for sends that failed on our side)
RANK = {"Sent": 1, "Delivered": 2, "Read": 3}


def enqueue(code_name: str, use_name: str):
	frappe.enqueue(
		"estate_ops.access.checkin_notice.send_notice",
		queue="short", enqueue_after_commit=True, code_name=code_name, use_name=use_name,
	)


# --- wording -------------------------------------------------------------------------------

def uses_left(code, use) -> int:
	"""Uses left on the code right after THIS check-in (not at the time of sending)."""
	used = sum(int(u.headcount or 0) for u in code.uses if u.idx <= use.idx)
	return int(code.max_uses or 0) - used


def uses_text(code, use) -> str:
	"""{{6}} of the free text."""
	left = uses_left(code, use)
	if left <= 0:
		return "This code is now used up."
	return f"{left} of {code.max_uses} uses left, valid until {history.fmt(code.valid_to)}."


def people_text(count) -> str:
	count = int(count or 1)
	return "1 person" if count == 1 else f"{count} people"


def entries_text(count) -> str:
	count = int(count or 0)
	return "1 entry" if count == 1 else f"{count} entries"


def notice_params(code, use) -> list[str]:
	"""The free-text values, in the order of FREE_TEXT_BODY."""
	visitor = clean(code.visitor)
	if code.code_type == "Special":  # a group entry: "Plumbers (3 people)", "Plumbers (1 person)"
		visitor = f"{visitor} ({people_text(use.headcount)})"
	return [
		visitor, history.mask_code(code.code), clean(use.gate) or gates.UNKNOWN_GATE_WORDING,
		history.fmt(use.used_on), gates.guard_label(use.guard), uses_text(code, use),
	]


def template_for(code, use) -> tuple[str, list[str]]:
	"""(key, values) of the approved template that fits: the code is finished after this entry (a Standard
	code, or the last use of a Special one) -> estavo_visitor_pass_used; otherwise the Special one with uses left."""
	visitor = clean(code.visitor)
	gate = clean(use.gate) or gates.UNKNOWN_GATE_WORDING
	when, guard = history.fmt(use.used_on), gates.guard_label(use.guard)
	left = uses_left(code, use)
	if left <= 0:
		return "visitor_pass_used", [visitor, gate, when, guard]
	return "visitor_pass_checkin", [visitor, people_text(use.headcount), gate, when, guard, entries_text(left)]


# What goes out as free text inside the 24-hour window (the wording the templates replaced).
FREE_TEXT_BODY = (
	"Estate gate update: {{1}} was checked in with your access code {{2}} at {{3}} on {{4}}, "
	"cleared by {{5}}. {{6}} Reply CODES to see your active codes."
)


def free_text(params: list[str]) -> str:
	text = FREE_TEXT_BODY
	for i, value in enumerate(params, 1):
		shown = value if i == 6 else f"*{value}*"  # WhatsApp bold; the closing sentence stays plain
		text = text.replace("{{%d}}" % i, shown)
	return text


# --- who gets it ---------------------------------------------------------------------------

def _skip_reason(code) -> str | None:
	if not int(get_setting(code.company, "notify_issuer_on_checkin") or 0):
		return "switched off in Estate Settings"
	if not code.requested_by:
		return "desk-issued"
	rows = frappe.get_all(
		"Unit Occupant", filters={"parent": code.unit, "parenttype": "Unit", "contact": code.requested_by},
		fields=["active_from", "active_to", "whatsapp_verified"],
	)
	active = [r for r in rows if is_active_row(r)]
	if not active or is_former(code.requested_by):
		return "issuer no longer active"
	if not any(r.whatsapp_verified for r in active):
		return "issuer not verified"
	if not frappe.db.get_value("Contact", code.requested_by, "mobile_no"):
		return "issuer has no mobile number"
	if not optin.is_opted_in(code.requested_by):
		return "number has not opted in"
	return None


# --- sending -------------------------------------------------------------------------------

def _set(use_name, **values):
	frappe.db.set_value("Access Code Use", use_name, values, update_modified=False)


def _log(code, use_name, status, contact, detail, message_id=None, channel="WhatsApp"):
	try:
		frappe.get_doc(
			{
				"doctype": "Estate Notification Log", "template_key": KEY, "channel": channel if status != "Skipped" else None,
				"status": status, "reference_doctype": "Access Code Use", "reference_name": use_name,
				"access_code": code.name, "access_code_use": use_name, "contact": contact, "detail": detail,
				"message_id": message_id, "delivery_status": "Sent" if message_id else None,
			}
		).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Check-in notice log insert failed", message=f"{code.name} / {use_name}")


def _message_id(response) -> str | None:
	try:
		return (response or {}).get("messages", [{}])[0].get("id")
	except Exception:
		return None


def send_notice(code_name: str, use_name: str, retry: bool = False):
	"""Decide and send the notice for one use row. Safe to call twice: a row that already has an
	outcome is left alone (only a send that failed on our side is retried, and only by the retry job)."""
	try:
		_send_notice(code_name, use_name, retry)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="Check-in notice failed", message=f"{code_name} / {use_name}")


def _send_notice(code_name, use_name, retry):
	row = frappe.db.sql(
		"select name, issuer_notice_status, issuer_notice_attempts, issuer_notice_message_id "
		"from `tabAccess Code Use` where name=%s and parent=%s for update",
		(use_name, code_name), as_dict=True,
	)
	if not row:
		return
	row = row[0]
	if row.issuer_notice_status:
		retryable = retry and row.issuer_notice_status == "Failed" and not row.issuer_notice_message_id and (row.issuer_notice_attempts or 0) <= MAX_RETRIES
		if not retryable:
			frappe.db.commit()
			return
	code = frappe.get_doc("Access Code", code_name)
	use = next((u for u in code.uses if u.name == use_name), None)
	if not use:
		frappe.db.commit()
		return

	reason = _skip_reason(code)
	if reason:
		_set(use_name, issuer_notice_status="Skipped", issuer_notice_reason=reason, issuer_notice_last_try=now_datetime())
		_log(code, use_name, "Skipped", code.requested_by, reason)
		frappe.db.commit()
		return

	contact = code.requested_by
	mobile = frappe.db.get_value("Contact", contact, "mobile_no")
	params = notice_params(code, use)
	attempts = (row.issuer_notice_attempts or 0) + 1
	try:
		if in_session_window(contact):
			response = client.send_text_message(wa_id(mobile), free_text(params))
			how = "free text (24h window)"
		else:
			template_key, template_values = template_for(code, use)
			template = template_name(code.company, template_key)
			if not template:
				reason = f"outside the 24-hour window and the {template_key} template is not approved yet"
				_set(use_name, issuer_notice_status="Skipped", issuer_notice_reason=reason, issuer_notice_last_try=now_datetime())
				_log(code, use_name, "Skipped", contact, reason)
				frappe.db.commit()
				return
			response = client.send_template_message(wa_id(mobile), template, template_values)
			how = template
	except Exception:
		frappe.log_error(title="Check-in notice not delivered", message=f"{code_name} / {use_name} / attempt {attempts}")
		_set(
			use_name, issuer_notice_status="Failed", issuer_notice_attempts=attempts, issuer_notice_last_try=now_datetime(),
			issuer_notice_reason="could not be sent" + ("" if attempts <= MAX_RETRIES else "; gave up after 3 retries"),
		)
		_log(code, use_name, "Failed", contact, f"attempt {attempts}")
		frappe.db.commit()
		return

	message_id = _message_id(response)
	_set(
		use_name, issuer_notice_status="Sent", issuer_notice_attempts=attempts, issuer_notice_last_try=now_datetime(),
		issuer_notice_message_id=message_id, issuer_notice_reason=how,
	)
	_log(code, use_name, "Sent", contact, how, message_id=message_id)
	frappe.db.commit()


@services.job("access_codes")
def retry_failed():
	"""Every minute: sends that failed on our side are tried again after 1, 5 and 15 minutes, then stay Failed."""
	rows = frappe.db.sql(
		"""select name, parent, issuer_notice_attempts as attempts, issuer_notice_last_try as last_try
		from `tabAccess Code Use`
		where issuer_notice_status='Failed' and ifnull(issuer_notice_message_id,'')=''
			and issuer_notice_attempts between 1 and %s order by issuer_notice_last_try limit 50""",
		(MAX_RETRIES,), as_dict=True,
	)
	for r in rows:
		wait = BACKOFF_MINUTES[min(r.attempts, len(BACKOFF_MINUTES)) - 1]
		if r.last_try and add_to_date(r.last_try, minutes=wait) <= now_datetime():
			send_notice(r.parent, r.name, retry=True)


# --- delivery statuses (Meta webhook) ---------------------------------------------------------

def apply_delivery_status(message_id: str, status: str, detail: str | None = None) -> bool:
	"""Record sent/delivered/read/failed for a notice we sent. Never moves backwards: Read beats
	Delivered beats Sent, Failed stays Failed, and a failure never overrides Delivered or Read.
	Duplicates and ids we don't know are ignored. Returns True if something changed."""
	new = (status or "").strip().capitalize()
	if not message_id or new not in ("Sent", "Delivered", "Read", "Failed"):
		return False
	log = frappe.db.sql(
		"select name, delivery_status, access_code_use from `tabEstate Notification Log` where message_id=%s limit 1 for update",
		(message_id,), as_dict=True,
	)
	if not log:
		return False
	log = log[0]
	current = log.delivery_status or "Sent"
	if current == "Failed" or new == current:
		return False
	if new == "Failed":
		if current != "Sent":
			return False
	elif RANK[new] <= RANK[current]:
		return False
	values = {"delivery_status": new}
	if new == "Failed":
		values["status"] = "Failed"
		values["detail"] = (detail or "WhatsApp reported the message as failed")[:500]
	frappe.db.set_value("Estate Notification Log", log.name, values, update_modified=False)
	if log.access_code_use:
		use_values = {"issuer_notice_status": new}
		if new == "Failed":
			use_values["issuer_notice_reason"] = (detail or "WhatsApp reported the message as failed")[:140]
		frappe.db.set_value("Access Code Use", log.access_code_use, use_values, update_modified=False)
	return True


def handle_status_event(event: dict):
	"""One entry of ``statuses`` from the webhook. Never replies to anyone."""
	errors = event.get("errors") or []
	detail = None
	if errors:
		detail = clean(errors[0].get("title") or errors[0].get("message") or "")
	apply_delivery_status(event.get("id"), event.get("status"), detail)
