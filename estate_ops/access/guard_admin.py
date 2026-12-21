"""The Estate Office's actions on Gate Guards (§3.3, §3.10, §3.11), the daily jobs, the summary and retention."""

import csv
import gzip
import io

import frappe

from estate_ops import services

from estate_ops import branding
from frappe.utils import add_days, cint, date_diff, format_datetime, get_datetime, getdate, now_datetime, today

from estate_ops.access import guard_keys, qr
from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

OFFICE_ROLES = {"System Manager", "Estate Administrator", "Estate Office"}
WINDOW_CLOSED = "window closed"
RESET_NOTE = "The estate office has reset your gate key limit. You can request up to 3 keys today."


def _office(name: str, reason: str | None = None):
	"""The guard, for an office action by someone of their estate. `reason` None = no reason needed."""
	if not OFFICE_ROLES & set(frappe.get_roles()):
		frappe.throw("Only the estate office can do this.", frappe.PermissionError)
	guard = frappe.get_doc("Gate Guard", name)
	mine = frappe.db.get_value("User", frappe.session.user, "estate_company")
	if mine and mine != guard.company:
		frappe.throw("That guard belongs to another estate.", frappe.PermissionError)
	if reason is not None and not reason.strip():
		frappe.throw("Give a reason.")
	return guard


# -- desk actions -------------------------------------------------------------


@frappe.whitelist()
def guard_status(guard: str) -> dict:
	_office(guard)
	session, key = guard_keys.active_session(guard), guard_keys.unused_key(guard)
	return {
		"on_duty_until": str(session.ends_on) if session else None,
		"key_valid_until": str(key.expires_on) if key else None,
		"keys_left": max(0, guard_keys.DAILY_LIMIT - guard_keys.keys_today(guard)),
		"switch_on": guard_keys.enabled(frappe.db.get_value("Gate Guard", guard, "company")),
	}


@frappe.whitelist(methods=["POST"])
def end_session(guard: str, reason: str):
	doc = _office(guard, reason)
	session = guard_keys.active_session(doc.name)
	if not session:
		frappe.throw("This guard has no session running.")
	guard_keys.end_session(session.name, "Ended by office", by=frappe.session.user, office_reason=reason)
	guard_keys.log_action(doc.name, "End session", reason, company=doc.company)


def _cancel_keys(guard: str, reason: str) -> int:
	names = frappe.get_all("Gate Key", filters={"guard": guard, "status": "Unused"}, pluck="name")
	for name in names:
		frappe.db.set_value("Gate Key", name, {"status": "Cancelled", "cancelled_by": frappe.session.user,
			"cancelled_on": now_datetime(), "cancel_reason": reason[:500]})
	return len(names)


@frappe.whitelist(methods=["POST"])
def cancel_key(guard: str, reason: str):
	doc = _office(guard, reason)
	if not guard_keys.unused_key(doc.name):
		frappe.throw("This guard has no unused key.")
	_cancel_keys(doc.name, reason)
	guard_keys.log_action(doc.name, "Cancel key", reason, company=doc.company)


@frappe.whitelist(methods=["POST"])
def reset_key_limit(guard: str, reason: str) -> dict:
	doc = _office(guard, reason)
	used = guard_keys.keys_today(doc.name)
	guard_keys.log_action(doc.name, "Reset key limit", reason, details=f"{used} key(s) issued before the reset", company=doc.company)
	frappe.db.commit()
	sent = False
	if guard_keys.enabled(doc.company) and _window_open(doc.name):
		sent = _send_text(doc, RESET_NOTE, "Key limit reset (desk)")
	return {"note_sent": sent}


def _window_open(guard: str) -> bool:
	"""The guard messaged the estate in the last 24 hours."""
	return bool(frappe.db.exists("WhatsApp Message Log",
		{"gate_guard": guard, "message_body": ["is", "set"], "creation": [">", add_days(now_datetime(), -1)]}))


def _log_outbound(guard, what: str, text: str, message_type: str, wamid: str | None):
	frappe.get_doc({
		"doctype": "WhatsApp Message Log", "message_id": wamid or f"desk-{frappe.generate_hash(length=20)}",
		"phone_number": guard.whatsapp_number.lstrip("+"), "gate_guard": guard.name, "matched_command": what,
		"reply_body": text, "message_type": message_type, "reply_message_ids": wamid,
	}).insert(ignore_permissions=True)


def _send_text(guard, text: str, what: str) -> bool:
	from estate_ops.whatsapp import client
	from estate_ops.whatsapp.delivery import message_id_of

	try:
		response = client.send_text_message(guard.whatsapp_number.lstrip("+"), text, reply=True)
	except Exception:
		frappe.log_error(title="Message to a guard not sent", message=frappe.get_traceback())
		return False
	_log_outbound(guard, what, text, "Text", message_id_of(response if isinstance(response, dict) else None))
	frappe.db.commit()
	return True


def _issue_at_desk(guard, via: str):
	if not guard_keys.enabled(guard.company):
		frappe.throw("Guard key login is switched off for this estate.")
	reply, why = guard_keys.issue(guard.name, via, frappe.session.user)
	if why:
		frappe.throw(why)
	return reply


@frappe.whitelist(methods=["POST"])
def send_key(guard: str) -> dict:
	"""Send a key to the guard's WhatsApp. Outside the 24-hour window no key is made: the desk offers Show key once."""
	from estate_ops.whatsapp import commands

	doc = _office(guard)
	if not _window_open(doc.name):
		return {"sent": False, "reason": WINDOW_CLOSED}
	reply = _issue_at_desk(doc, "Desk send")
	sent = []
	try:
		ids = commands.send_reply(doc.whatsapp_number.lstrip("+"), [reply], sent)
	except Exception:
		frappe.log_error(title="Gate key not sent", message=frappe.get_traceback())
		_cancel_keys(doc.name, "Could not be sent")
		frappe.db.commit()
		frappe.throw("WhatsApp did not accept the message. Use Show key once.")
	_log_outbound(doc, "GATE (desk)", sent[0][1], sent[0][0], ids[0])
	return {"sent": True}


@frappe.whitelist(methods=["POST"])
def show_key(guard: str) -> dict:
	"""A key as a picture only, for the guard to scan off the office screen. The key is never returned as text."""
	doc = _office(guard)
	reply = _issue_at_desk(doc, "Desk show")
	return {"image": qr.data_uri(reply.png()), "guard": doc.full_name}


@frappe.whitelist(methods=["POST"])
def disable(guard: str, reason: str):
	doc = _office(guard, reason)
	if doc.status != "Active":
		frappe.throw("This guard is not active.")
	_disable(doc, "Office", reason, frappe.session.user)


def _disable(doc, because: str, reason: str, by: str):
	session = guard_keys.active_session(doc.name)
	if session:
		guard_keys.end_session(session.name, "Guard disabled", by=by)
	_cancel_keys(doc.name, "Guard disabled")
	doc.db_set({"status": "Disabled", "disabled_reason": because, "disabled_note": reason if because == "Office" else None,
		"disabled_on": now_datetime()})
	if doc.user:
		frappe.db.set_value("User", doc.user, "enabled", 0)
	guard_keys.log_action(doc.name, "Disable", reason, by=by, company=doc.company)


@frappe.whitelist(methods=["POST"])
def enable(guard: str, reason: str):
	doc = _office(guard, reason)
	if doc.status != "Disabled":
		frappe.throw("Only a disabled guard can be re-enabled.")
	doc.db_set({"status": "Active", "disabled_reason": None, "disabled_note": None, "disabled_on": None, "last_enabled_on": now_datetime()})
	if doc.user:
		frappe.db.set_value("User", doc.user, "enabled", 1)
	guard_keys.log_action(doc.name, "Re-enable", reason, company=doc.company)


@frappe.whitelist(methods=["POST"])
def delist(guard: str, reason: str):
	doc = _office(guard, reason)
	if doc.status == guard_keys.FORMER:
		frappe.throw("This guard has already been removed.")
	guard_keys.log_action(doc.name, "Delist", reason, company=doc.company)
	expunge(doc, reason, frappe.session.user)


# -- expunge ------------------------------------------------------------------


def expunge(doc, reason: str, by: str):
	"""Delete the number and every personal detail; leave a "Former guard" record with the display name."""
	session = guard_keys.active_session(doc.name)
	if session:
		guard_keys.end_session(session.name, "Guard disabled", by=by)
	for name in frappe.get_all("Gate Key", filters={"guard": doc.name, "status": ["in", ["Unused", "Cancelled", "Expired"]]}, pluck="name"):
		if not frappe.db.exists("Gate Session", {"gate_key": name}):
			frappe.db.delete("Gate Key", {"name": name})
	display = guard_keys.label(doc.full_name)
	doc.db_set({"status": guard_keys.FORMER, "full_name": display, "whatsapp_number": None, "phone_key": None, "default_gate": None,
		"disabled_reason": None, "disabled_note": None, "expunged_on": now_datetime()})
	frappe.db.delete("Version", {"ref_doctype": "Gate Guard", "docname": doc.name})
	for name in frappe.get_all("WhatsApp Message Log", filters={"gate_guard": doc.name}, pluck="name"):
		frappe.db.set_value("WhatsApp Message Log", name, "phone_number", "", update_modified=False)
	if doc.user:
		_strip_user(doc, display)
	guard_keys.log_action(doc.name, "Expunge", reason, by=by, company=doc.company)


def _strip_user(doc, display: str):
	user = doc.user
	placeholder = f"{doc.name}@guards.{user.split('@')[-1]}".lower() if "@guards." not in user else None
	if placeholder:  # a linked account: its address is personal too
		domain = frappe.db.get_value("Estate Settings", doc.company, "resident_email_domain") or branding.SERVICE_DOMAIN
		placeholder = f"{doc.name}@guards.{domain}".lower()
	first, _, last = display.partition(" ")
	frappe.db.set_value("User", user, {"enabled": 0, "first_name": first, "last_name": last, "full_name": display, "username": None,
		"mobile_no": None, "phone": None, "birth_date": None, "gender": None, "location": None, "user_image": None, "is_placeholder_email": 1})
	for contact in frappe.get_all("Contact", filters={"user": user}, pluck="name"):
		if not frappe.db.exists("Dynamic Link", {"parent": contact, "parenttype": "Contact", "link_doctype": "Customer"}):
			frappe.delete_doc("Contact", contact, force=1, ignore_permissions=True, delete_permanently=True)
	frappe.db.delete("Version", {"ref_doctype": "User", "docname": user})
	if placeholder:
		from frappe.model.rename_doc import rename_doc  # the office has no right to rename users itself

		rename_doc("User", user, placeholder, force=True, ignore_permissions=True, show_alert=False, rebuild_search=False)
		doc.db_set("user", placeholder, update_modified=False)
		frappe.db.set_value("User", placeholder, {"email": placeholder, "username": None})


# -- daily jobs ---------------------------------------------------------------


def _companies_on() -> list:
	return frappe.get_all("Estate Settings", filters={guard_keys.SWITCH: 1}, pluck="name")


def apply_inactivity():
	"""Disable a guard after N days without a key redeemed. The clock runs from the latest of the last login,
	registration, the last re-enable and the day key login was switched on."""
	for company in _companies_on():
		limit = cint(get_setting(company, "guard_inactivity_disable_days"))
		switched_on = frappe.db.get_value("Estate Settings", company, "guard_key_login_enabled_on")
		for name in frappe.get_all("Gate Guard", filters={"company": company, "status": "Active"}, pluck="name"):
			doc = frappe.get_doc("Gate Guard", name)
			clock = max(get_datetime(d) for d in (doc.registered_on or doc.creation, doc.last_login_on, doc.last_enabled_on, switched_on) if d)
			if limit > 0 and date_diff(today(), getdate(clock)) >= limit:
				_disable(doc, "Inactivity", f"No login for {limit} days", "system")
	frappe.db.commit()


def apply_expunge():
	for company in _companies_on():
		limit = cint(get_setting(company, "guard_expunge_after_disabled_days"))
		for name in frappe.get_all("Gate Guard", filters={"company": company, "status": "Disabled"}, pluck="name"):
			doc = frappe.get_doc("Gate Guard", name)
			if limit > 0 and doc.disabled_on and date_diff(today(), getdate(doc.disabled_on)) >= limit:
				expunge(doc, f"Disabled for {limit} days", "system")
				frappe.db.commit()


@services.job("access_codes")
def run_daily():
	apply_inactivity()
	apply_expunge()


# -- the daily summary (§3.6) -------------------------------------------------


def summary_lines(company: str, day=None) -> list:
	day = getdate(day or today())
	window = ["between", [f"{day} 00:00:00", f"{day} 23:59:59.999999"]]
	names = {g.name: g.full_name for g in frappe.get_all("Gate Guard", filters={"company": company}, fields=["name", "full_name"])}
	lines = []

	def add(title, rows):
		if rows:
			lines.append(f"{title} ({len(rows)})")
			lines.extend(f"  - {row}" for row in rows)

	sessions = frappe.get_all("Gate Session", filters={"company": company, "started_on": window},
		fields=["guard", "started_on", "ends_on", "taken_over_from", "taken_over_from_user"], order_by="started_on")
	add("Sessions", [f"{names.get(s.guard, s.guard)}: {format_datetime(s.started_on, 'h:mm a')} to {format_datetime(s.ends_on, 'd MMM, h:mm a')}" for s in sessions])
	add("Hand-overs", [f"{names.get(s.guard, s.guard)} took over from "
		+ (names.get(frappe.db.get_value("Gate Session", s.taken_over_from, "guard"), "another guard") if s.taken_over_from else f"staff ({s.taken_over_from_user})")
		for s in sessions if s.taken_over_from or s.taken_over_from_user])
	keys = frappe.get_all("Gate Key", filters={"company": company, "issued_on": window}, fields=["guard", "status", "issued_via", "issued_by"])
	add("Keys issued", [f"{names.get(k.guard, k.guard)} ({k.issued_via})" for k in keys])
	add("Keys that expired unused", [names.get(k.guard, k.guard) for k in keys if k.status == "Expired"])
	log = frappe.get_all("Gate Guard Action Log", filters={"company": ["in", [company, ""]], "done_on": window},
		fields=["guard", "action", "done_by", "reason", "details"], order_by="done_on")
	for action in ("Reset key limit", "End session", "Cancel key", "GATE refused", "Wrong key", "Key re-used", "Device blocked",
			"Disable", "Re-enable", "Delist", "Expunge", "Session length change"):
		add(action, [" · ".join(filter(None, [names.get(r.guard, r.guard), r.done_by, r.reason or r.details])) for r in log if r.action == action])
	return lines


@services.job("access_codes")
def send_daily_summary(day=None):
	"""A system alert: it goes whatever the notifications switch says."""
	for company in _companies_on():
		lines = summary_lines(company, day)
		if not lines:
			continue
		recipients = guard_keys.office_emails(company)
		if recipients:
			frappe.sendmail(recipients=recipients, subject=f"Gate summary, {company}, {getdate(day or today())}",
				message="<br>".join(frappe.utils.escape_html(line) for line in lines), now=False)


# -- retention (§3.9) ---------------------------------------------------------

BATCH = 500


def _csv_gz(rows: list, columns: list) -> bytes:
	out = io.StringIO()
	writer = csv.DictWriter(out, fieldnames=columns)
	writer.writeheader()
	writer.writerows(rows)
	return gzip.compress(out.getvalue().encode())


def _export_then_delete(doctype: str, names: list, columns: list):
	"""Encrypted, compressed CSV to R2; deleted only after the upload reads back identical."""
	from estate_ops.retention import archive

	if not names:
		return 0
	rows = frappe.get_all(doctype, filters={"name": ["in", names]}, fields=columns)
	cfg = archive._config()
	key = f"gate/{doctype.lower().replace(' ', '-')}/{now_datetime():%Y/%m/%Y%m%d-%H%M%S}-{frappe.generate_hash(length=6)}.csv.gz.age"
	archive.upload_and_verify(key, archive.encrypt(_csv_gz(rows, columns), cfg["age_recipient"]))
	frappe.db.delete(doctype, {"name": ["in", names]})
	frappe.db.commit()
	return len(names)


@services.job("access_codes")
def purge():
	"""Nightly. Key fingerprints are not exported; a failed upload deletes nothing."""
	for company in frappe.get_all("Estate Settings", pluck="name"):
		days = max(365, cint(get_setting(company, "gate_record_retention_days")))
		cutoff = add_days(now_datetime(), -days)
		kept = {r[0] for r in frappe.db.sql("select distinct gate_session from `tabAccess Code Use` where ifnull(gate_session, '') != ''")}
		kept |= {r[0] for r in frappe.db.sql("select distinct gate_session from `tabGate Exit Check` where ifnull(gate_session, '') != ''")}
		sessions = [n for n in frappe.get_all("Gate Session", filters={"company": company, "ended_on": ["<", cutoff]},
			pluck="name", order_by="ended_on", limit=BATCH + len(kept)) if n not in kept][:BATCH]
		_export_then_delete("Gate Session", sessions, ["name", "guard", "company", "user", "gate_key", "started_on", "ends_on", "ended_on",
			"end_reason", "ended_by", "office_reason", "handed_over_to", "taken_over_from", "taken_over_from_user", "gate", "ip"])
		held = set(frappe.get_all("Gate Session", filters={"gate_key": ["is", "set"]}, pluck="gate_key"))
		keys = [n for n in frappe.get_all("Gate Key", filters={"company": company, "issued_on": ["<", cutoff], "status": ["!=", "Unused"]},
			pluck="name", order_by="issued_on", limit=BATCH + len(held)) if n not in held][:BATCH]
		_export_then_delete("Gate Key", keys, ["name", "guard", "company", "status", "issued_via", "issued_by", "issued_on", "expires_on",
			"session_hours", "cancelled_by", "cancelled_on", "cancel_reason", "used_on", "used_ip", "used_user_agent"])
		unmatched = frappe.get_all("Gate Exit Check", filters={"company": ["in", [company, ""]], "request": ["is", "not set"], "checked_on": ["<", cutoff]},
			pluck="name", order_by="checked_on", limit=BATCH)
		_export_then_delete("Gate Exit Check", unmatched, ["name", "reference", "company", "result", "guard", "gate_session", "gate", "checked_on"])
		years = max(1, cint(get_setting(company, "gate_action_log_retention_years")))
		frappe.db.delete("Gate Guard Action Log", {"company": company, "done_on": ["<", add_days(now_datetime(), -365 * years)]})
		frappe.db.commit()
