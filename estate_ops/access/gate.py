"""Guard verification endpoints (Security Gate role) -- spec section 4.

Two steps, both whitelisted and role-checked:

* ``lookup(code)``: read-only. Tells the guard valid/invalid (and why),
  visitor, unit, type, time left and uses remaining.
* ``check_in(code, headcount, gate, note)``: records an entry. Takes a row
  lock on the Access Code (``for_update``) and re-checks everything inside
  it, so two guards verifying the same code at the same moment can never
  exceed ``max_uses``.

Guards only ever see: valid/invalid + reason, visitor description, unit,
type, time left, uses remaining. Nothing about the resident.
"""

import frappe
from frappe import _
from frappe.utils import add_days, cint, format_date, format_datetime, get_datetime, getdate, now_datetime, today

from estate_ops.utils.address import unit_address
from estate_ops.access import checkin_notice, gates, guard_keys
from estate_ops.access.service import time_left_text
from estate_ops.utils import lifecycle
from estate_ops.whatsapp.ratelimit import check_rate_limit

GATE_ROLES = {"Security Gate", "Estate Manager", "Estate President", "Estate Office", "System Manager"}
MAX_BAD_CODES = 10  # invalid-code attempts per guard per 5 minutes


def _require_gate_role():
	if frappe.session.user == "Guest" or not GATE_ROLES & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)


def _find(code: str):
	"""The most relevant Access Code row for these digits: an Active one if any,
	otherwise the most recent."""
	code = (code or "").strip()
	if not code.isdigit() or len(code) != 6:
		return None
	name = frappe.db.get_value("Access Code", {"code": code, "status": "Active"}, "name")
	if not name:
		name = frappe.db.get_value("Access Code", {"code": code}, "name", order_by="creation desc")
	return name


def _expire_if_due(doc) -> bool:
	if doc.status == "Active" and get_datetime(doc.valid_to) < now_datetime():
		doc.db_set("status", "Expired", update_modified=False)
		doc.status = "Expired"
		return True
	return False


def _cancel_if_on_hold(doc) -> bool:
	"""Safety net: a code of a suspended unit is cancelled even if the monthly job has
	not reached it yet (spec §2)."""
	if doc.status != "Active":
		return False
	from estate_ops.access import hold
	from estate_ops.utils.account_status import get_customer_account_status

	occupant = frappe.db.get_value("Unit", doc.unit, "occupant")
	reason = hold.CANCEL_REASON if hold.current(doc.unit) else None
	if not reason and occupant and get_customer_account_status(occupant, doc.unit)["status"] == "Suspended":
		reason = "Account on hold"
	if reason:
		doc.status = "Cancelled"
		doc.cancel_reason = reason
		doc.save(ignore_permissions=True)
		return True
	return False


def _summary(doc) -> dict:
	remaining = max(0, doc.max_uses - doc.uses_count)
	valid = doc.status == "Active" and remaining > 0
	reason = None
	if not valid:
		reason = {
			"Used": "already used",
			"Expired": "expired",
			"Cancelled": "cancelled",
		}.get(doc.status, "not valid")
	return {
		"found": True,
		"valid": valid,
		"reason": reason,
		"code": doc.code,
		"visitor": doc.visitor,
		"unit": unit_address(doc.unit),
		"type": doc.code_type,
		"status": doc.status,
		"time_left": time_left_text(doc.valid_to) if doc.status == "Active" else None,
		"valid_to": str(doc.valid_to),
		"max_uses": doc.max_uses,
		"uses_remaining": remaining,
	}


@frappe.whitelist()
def lookup(code: str) -> dict:
	_require_gate_role()
	name = _find(code)
	if not name:
		if not check_rate_limit(f"gate_bad:{frappe.session.user}", limit=MAX_BAD_CODES, window_seconds=300):
			frappe.throw(_("Too many invalid codes. Wait a few minutes or call the estate office."))
		return {"found": False, "valid": False, "reason": "no such code"}
	doc = frappe.get_doc("Access Code", name)
	if _expire_if_due(doc) or _cancel_if_on_hold(doc):
		frappe.db.commit()
	return _summary(doc)


@frappe.whitelist()
def check_in(code: str, headcount: int = 1, gate: str = "", note: str = "") -> dict:
	_require_gate_role()
	name = _find(code)
	if not name:
		return {"ok": False, "error": "no such code"}

	headcount = cint(headcount)
	# Row lock: everything below is decided while holding it.
	doc = frappe.get_doc("Access Code", name, for_update=True)
	if _expire_if_due(doc):
		frappe.db.commit()
		return {"ok": False, "error": "expired", **_summary(doc)}
	if _cancel_if_on_hold(doc):
		frappe.db.commit()
		return {"ok": False, "error": "account on hold", **_summary(doc)}

	summary = _summary(doc)
	if not summary["valid"]:
		return {"ok": False, "error": summary["reason"], **summary}

	remaining = doc.max_uses - doc.uses_count
	if doc.code_type == "Standard":
		headcount = 1
	elif headcount < 1:
		return {"ok": False, "error": "headcount must be at least 1", **summary}
	elif headcount > remaining:
		return {
			"ok": False,
			"error": f"headcount {headcount} is more than the {remaining} use(s) remaining",
			**summary,
		}

	entered_at = now_datetime()
	chosen = gates.resolve(frappe.session.user, gates.guard_company(frappe.session.user, doc.company), gate)
	use = doc.append(
		"uses",
		{
			"used_on": entered_at,
			"headcount": headcount,
			"gate": chosen["gate"],
			"gate_requested": chosen["requested"] if chosen["fallback"] else "",
			"gate_fallback": chosen["fallback"],
			"guard": frappe.session.user,
			"gate_session": guard_keys.current_session_name(),
			"note": (note or "")[:500],
		},
	)
	doc.uses_count += headcount
	if doc.uses_count >= doc.max_uses:
		doc.status = "Used"
	doc.save(ignore_permissions=True)
	use_name = use.name
	frappe.db.commit()
	# After the commit, in the background: it never slows the gate, and a failed send never undoes the entry.
	try:
		checkin_notice.enqueue(doc.name, use_name)
	except Exception:
		frappe.log_error(title="Check-in notice not queued", message=f"{doc.name} / {use_name}")
	return {
		"ok": True,
		"admitted": headcount,
		"entered_at": format_datetime(entered_at, "d MMM yyyy, h:mm:ss a"),
		"gate": chosen["gate"] or gates.UNKNOWN_GATE_WORDING,
		"gate_note": chosen["fallback"],
		**_summary(doc),
	}


@frappe.whitelist()
def gate_options() -> dict:
	"""The /gate picker: active gates of the guard's estate and the defaults to preselect from."""
	_require_gate_role()
	company = gates.guard_company(frappe.session.user)
	return gates.options_for(frappe.session.user, company)


EXIT_VALID_BEFORE, EXIT_VALID_AFTER = 3, 7  # days around the expected move-out date


def _exit_result(reference: str, company: str | None):
	"""(Move Out Request row or None, result words)."""
	row = frappe.db.get_value(
		"Move Out Request", reference, ["company", "person_name", "unit_address", "expected_date", "status", "departed_on"], as_dict=True
	) if reference else None
	if row:
		lifecycle.require(row.company, "enable_gate_exit_check")
	if not row or row.status not in ("Completed", "Cancelled") or (company and row.company != company):
		return None, "Not found"
	day = getdate(row.expected_date)
	if row.status == "Cancelled":
		return row, "Cancelled"
	if not add_days(day, -EXIT_VALID_BEFORE) <= getdate(today()) <= add_days(day, EXIT_VALID_AFTER):
		return row, "Not valid today"
	return row, "Valid"


def _gate_of(company: str | None, requested: str) -> str:
	return gates.resolve(frappe.session.user, company, requested)["gate"]


@frappe.whitelist()
def exit_check(reference: str, gate: str = "") -> dict:
	"""/gate "Cleared exits": is this printed exit form genuine and current? Name, unit and date only: never a
	balance, a refund or a phone number. Every check is logged."""
	_require_gate_role()
	company = gates.guard_company(frappe.session.user)
	if company:
		lifecycle.require(company, "enable_gate_exit_check")
	reference = (reference or "").strip().upper()[:140]
	row, result = _exit_result(reference, company)
	if not row and not check_rate_limit(f"gate_bad_exit:{frappe.session.user}", limit=MAX_BAD_CODES, window_seconds=300):
		frappe.throw(_("Too many unknown references. Wait a few minutes or call the estate office."))
	if reference:
		of = row.company if row else company
		frappe.get_doc({
			"doctype": "Gate Exit Check", "request": reference if row else None, "reference": reference, "company": of,
			"result": result, "guard": frappe.session.user, "gate_session": guard_keys.current_session_name(),
			"gate": _gate_of(of, gate) or None, "checked_on": now_datetime(),
		}).insert(ignore_permissions=True)
		frappe.db.commit()
	if not row:
		return {"found": False, "valid": False, "result": result}
	return {"found": True, "valid": result == "Valid", "result": result, "reference": reference, "name": row.person_name,
		"unit": row.unit_address, "date": format_date(getdate(row.expected_date), "d MMM yyyy"),
		"departed": format_datetime(row.departed_on, "d MMM, h:mm a") if row.departed_on else None}


@frappe.whitelist(methods=["POST"])
def record_departure(reference: str, gate: str = "") -> dict:
	"""Stamp that the household has left: once, and only while the exit form is still valid. It changes nothing else."""
	_require_gate_role()
	company = gates.guard_company(frappe.session.user)
	if company:
		lifecycle.require(company, "enable_gate_exit_check")
	reference = (reference or "").strip().upper()[:140]
	frappe.db.commit()
	guard_keys.lock_row("Move Out Request", "name", reference)  # two taps, one departure
	row, result = _exit_result(reference, company)
	if result != "Valid":
		return {"ok": False, "error": result}
	if row.departed_on:
		return {"ok": False, "error": f"Departure already recorded at {format_datetime(row.departed_on, 'd MMM, h:mm a')}"}
	left = now_datetime()
	chosen = _gate_of(row.company, gate)
	frappe.db.set_value("Move Out Request", reference,
		{"departed_on": left, "departed_by": frappe.session.user, "departed_gate": chosen or None})
	frappe.db.commit()
	_tell_office_of_departure(row, left, chosen)
	return {"ok": True, "departed": format_datetime(left, "d MMM, h:mm a")}


def _tell_office_of_departure(row, left, gate: str):
	"""Follows one person's action, so it goes with the notifications switch off (§8)."""
	users = frappe.db.sql(
		"""select distinct u.name, u.estate_company from `tabUser` u join `tabHas Role` r on r.parent = u.name and r.parenttype = 'User'
		where u.enabled = 1 and u.user_type = 'System User' and u.name != 'Administrator' and r.role in ('Estate Manager', 'Estate President', 'Estate Office')""",
		as_dict=True,
	)
	recipients = [u.name for u in users if not u.estate_company or u.estate_company == row.company]
	if not recipients:
		return
	line = (f"Unit {row.unit_address} left at {format_datetime(left, 'd MMM yyyy, h:mm a')}, "
		f"cleared by {gates.guard_label(frappe.session.user)} at {gate or gates.UNKNOWN_GATE_WORDING}")
	try:
		frappe.sendmail(recipients=recipients, subject=f"Departure recorded: {row.unit_address}", message=frappe.utils.escape_html(line), now=False)
	except Exception:
		frappe.log_error(title="Departure email not queued", message=frappe.get_traceback())
