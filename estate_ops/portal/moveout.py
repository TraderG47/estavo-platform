"""Two-step move-out (move-in/out addendum §3): Initiate, then Complete, recorded on a Move Out Request, with the exit
form. A request that needs the landlord's clearance waits for it (or for the Estate President's override), and Complete
is refused until the request is cleared. The money that moves on the date is billing/transfers.py."""

import base64
import io

import functools

import frappe

from estate_ops import services
from dateutil.relativedelta import relativedelta
from frappe import _
from frappe.utils import format_date, format_datetime, getdate, now_datetime, today
from frappe.utils.pdf import get_pdf

from estate_ops.billing import transfers
from estate_ops.portal import archive, landlord, self_dealing
from estate_ops.utils import lifecycle
from estate_ops.utils import ownership
from estate_ops.utils.address import unit_address
from estate_ops.utils.money import naira

SWITCH = "enable_two_step_moveout"
AWAITING, CLEARED, OVERRIDDEN = "Awaiting landlord clearance", "Cleared", "Cleared by override"
COMPLETED, CANCELLED = "Completed", "Cancelled"
CLEARANCE, OVERRIDE = "enable_landlord_clearance", "enable_clearance_override"
SHORT_LET_LINE = "Not required (short-let)"


def _bulk_run(fn):
	"""Everything this produces is a bulk or automated send (spec 9a): held while the master switch is off."""

	@functools.wraps(fn)
	def inner(*args, **kwargs):
		from estate_ops.whatsapp import notify

		with notify.bulk():
			return fn(*args, **kwargs)

	return inner


def _require_manager():
	if not archive.MOVE_OUT_ROLES & set(frappe.get_roles()):
		frappe.throw(_("Move-out is for the Estate Administrator and the Estate Office."), frappe.PermissionError)


def _guard(action, unit_name, customer):
	owner = landlord.effective_owner(unit_name)[0]
	self_dealing.check(action, [customer, owner], "Unit", unit_name)


def _current(row) -> bool:
	return bool(row.contact) and (not row.active_to or str(row.active_to) >= today())


def open_requests(unit_name: str) -> list:
	"""Requests that have not taken effect yet (including completed ahead of their date)."""
	return frappe.db.sql(
		"""select name, status, move_type, contact, person_name, expected_date, completed_on from `tabMove Out Request`
		where unit = %s and status != %s and applied_on is null order by creation""",
		(unit_name, CANCELLED),
		as_dict=True,
	)


def _block(unit):
	block = frappe.db.get_value("Building", unit.building, "block")
	return block, bool(block) and not frappe.db.get_value("Block", block, "requires_landlord_clearance")


def clearance_for(unit, household: bool) -> tuple:
	"""(status, the exit form's clearance line) for a new request."""
	if not household:
		return CLEARED, "Not required (single member)"
	if unit.is_short_let:
		return CLEARED, SHORT_LET_LINE
	block, exempt = _block(unit)
	if exempt:
		return CLEARED, f"Not required ({block})"
	if unit.owner_occupied:
		return CLEARED, "Owner-occupier"
	if not lifecycle.is_enabled(unit.company, "enable_landlord_clearance"):
		return CLEARED, "Not required (landlord clearance switched off)"
	if not landlord.effective_owner(unit.name)[0]:
		if ownership.occupant_services_only(unit.building):
			return CLEARED, "Not required (no owner on record)"
		frappe.throw(_("Record the unit's owner before starting a move-out."))
	return AWAITING, "Awaiting the landlord"


@frappe.whitelist()
def initiate(unit_name: str, row_name: str, expected_date: str):
	_require_manager()
	unit = frappe.get_doc("Unit", unit_name, for_update=True)
	lifecycle.require(unit.company, SWITCH)
	row = next((r for r in unit.occupants if r.name == row_name and _current(r)), None)
	if not row:
		frappe.throw(_("Choose a current occupant of this unit."))
	if not expected_date:
		frappe.throw(_("Give the expected move-out date (the last day in the estate)."))
	household = bool(row.is_primary)
	for other in open_requests(unit_name):
		if household or other.move_type == "Household" or other.contact == row.contact:
			frappe.throw(_("There is already an open move-out for this unit: {0}.").format(other.name))
	_guard("Initiate move-out", unit_name, row.customer)
	status, line = clearance_for(unit, household)
	doc = frappe.get_doc(
		{
			"doctype": "Move Out Request", "company": unit.company, "unit": unit_name, "unit_address": unit_address(unit_name),
			"contact": row.contact, "person_name": _name(row.contact), "person_role": row.role, "occupant_row": row.name,
			"customer": row.customer, "move_type": "Household" if household else "Single member",
			"expected_date": getdate(expected_date), "status": status, "clearance_line": line,
			"initiated_by": frappe.session.user, "initiated_on": now_datetime(), "short_let": int(unit.is_short_let or 0),
		}
	)
	_set_people(doc, unit, row)
	doc.insert(ignore_permissions=True)
	if status == AWAITING:
		_ask_landlord(doc, "moveout_clearance_request")
	frappe.db.commit()
	return {"name": doc.name, "status": doc.status}


def _name(contact):
	return frappe.db.get_value("Contact", contact, "full_name") or contact


def _set_people(doc, unit, row):
	"""The mover, then (for a household move) every other person registered in the household."""
	rows = [row]
	if row.is_primary:
		rows += [r for r in unit.occupants if r.name != row.name and _current(r)]
	doc.set("people", [])
	for r in rows:
		doc.append("people", {"contact": r.contact, "person_name": _name(r.contact), "role": r.role,
			"phone": frappe.db.get_value("Contact", r.contact, "mobile_no"), "is_leaving": 1})


@frappe.whitelist()
def complete(name: str):
	_require_manager()
	doc = frappe.get_doc("Move Out Request", name, for_update=True)
	lifecycle.require(doc.company, SWITCH)
	if doc.status not in (CLEARED, OVERRIDDEN):
		frappe.throw(_("Complete is only possible once the request is cleared (it is {0}).").format(doc.status))
	unit = frappe.get_doc("Unit", doc.unit, for_update=True)
	row = _request_row(unit, doc)
	if not row:
		frappe.throw(_("The household has changed since this move-out was initiated. Cancel it and initiate again."))
	_guard("Complete move-out", doc.unit, doc.customer)
	_set_people(doc, unit, row)  # as the household is on the day it is authorised
	_finish(doc, unit)
	doc.save(ignore_permissions=True)
	if getdate(doc.expected_date) <= getdate(today()):
		apply(doc.name)
	frappe.db.commit()
	form = _issue_exit_form(doc.name)
	return {"name": doc.name, "applied": bool(frappe.db.get_value("Move Out Request", name, "applied_on")), "exit_form": form}


def _request_row(unit, doc):
	row = next((r for r in unit.occupants if r.name == doc.occupant_row and _current(r)), None)
	return row if row and bool(row.is_primary) == (doc.move_type == "Household") else None


def _finish(doc, unit):
	"""Mark Completed and take the snapshot the exit form shows."""
	doc.status = COMPLETED
	doc.completed_by, doc.completed_on = frappe.session.user, now_datetime()
	doc.residence_length = residence_length(unit.company, doc.contact, doc.expected_date)
	if doc.move_type != "Household":
		doc.balance_line = "Not applicable (single member)"
	else:
		doc.balance_line = transfers.balance_line(doc) or balance_line(doc.customer)


def record_single_step(unit, row):
	"""The one-step Archive / Move Out (two-step switched off), recorded so that it too has an exit form."""
	household = bool(row.is_primary)
	doc = frappe.get_doc(
		{
			"doctype": "Move Out Request", "company": unit.company, "unit": unit.name, "unit_address": unit_address(unit.name),
			"contact": row.contact, "person_name": _name(row.contact), "person_role": row.role, "occupant_row": row.name,
			"customer": row.customer, "move_type": "Household" if household else "Single member", "expected_date": today(),
			"clearance_line": _single_step_clearance(unit, household),
			"initiated_by": frappe.session.user, "initiated_on": now_datetime(), "short_let": int(unit.is_short_let or 0),
		}
	)
	_set_people(doc, unit, row)
	doc.status, doc.completed_by, doc.completed_on = COMPLETED, frappe.session.user, now_datetime()
	doc.residence_length = residence_length(unit.company, doc.contact, doc.expected_date)
	# the one-step move-out moves no money, so it keeps the plain balance wording
	doc.balance_line = balance_line(doc.customer) if household else "Not applicable (single member)"
	doc.applied_on = now_datetime()
	return doc


def _single_step_clearance(unit, household: bool) -> str:
	if not household:
		return "Not required (single member)"
	block, exempt = _block(unit)
	if exempt:
		return f"Not required ({block})"
	return "Owner-occupier" if unit.owner_occupied else "Not required (one-step move-out)"


def apply(name: str) -> bool:
	"""Give a completed move-out its effect (on or after the move-out date). Safe to re-run."""
	doc = frappe.get_doc("Move Out Request", name, for_update=True)
	if doc.status != COMPLETED or doc.applied_on or getdate(doc.expected_date) > getdate(today()):
		return False
	unit = frappe.get_doc("Unit", doc.unit)
	row = _request_row(unit, doc)
	if not row:
		doc.add_comment("Info", "Not applied: the household changed after this move-out was completed. Cancel it and initiate again.")
		frappe.log_error(title="Move-out not applied: household changed", message=name)
		return False
	archive.move_out(unit, row, doc.expected_date)
	transfers.settle_on_departure(doc)
	doc.db_set("applied_on", now_datetime())
	return True


@services.job("move_out")
def apply_due():
	"""Daily at 01:00: move-outs completed ahead of their date."""
	for name in frappe.get_all("Move Out Request", filters={"status": COMPLETED, "applied_on": ["is", "not set"], "expected_date": ["<=", today()]}, pluck="name"):
		try:
			apply(name)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="Scheduled move-out failed", message=name)


@frappe.whitelist()
def cancel(name: str, reason: str):
	_require_manager()
	doc = frappe.get_doc("Move Out Request", name, for_update=True)
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("A reason is required."))
	if doc.status == CANCELLED or doc.applied_on:
		frappe.throw(_("This move-out has already taken effect or been cancelled."))
	_guard("Cancel move-out", doc.unit, doc.customer)
	doc.status = CANCELLED
	doc.cancelled_by, doc.cancelled_on, doc.cancel_reason = frappe.session.user, now_datetime(), reason
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	return doc.status


# -- landlord clearance and the Estate President's override ----------------------------------------


def _date(value) -> str:
	return format_date(value, "d MMM yyyy")


def tell_owner(doc, key, params, subject, text):
	"""A notice to the unit's owner. Set off by a person, so not held by the notifications master switch."""
	from estate_ops.whatsapp import notify

	_customer, contact = landlord.effective_owner(doc.unit)
	if not contact:
		doc.add_comment("Info", f"The owner has no contact on record, so they were not told ({subject}).")
		return
	notify._enqueue("send_person_notice", key=key, company=doc.company, contact=contact, params=params, subject=subject,
		text=text, reference=(doc.doctype, f"{doc.name}:{key}:{today()}"))


def _ask_landlord(doc, key):
	owed = naira(max(transfers.net_balance(doc.customer, doc.company), 0))
	date = _date(doc.expected_date)
	transfer = (" If this balance is not settled before departure, it will be transferred to your account for settlement."
		if transfers.transfer_target(doc) else "")
	text = (f"Estate notice: {doc.person_name} is due to move out of {doc.unit_address} on {date}. The household's "
		f"outstanding balance is {owed}.{transfer} Send LOGIN to this number and clear the exit under My properties.")
	tell_owner(doc, key, [doc.person_name, doc.unit_address, date, owed], "A move-out needs your clearance", text)


def _tell_household(doc, key, params, subject, text):
	from estate_ops.whatsapp import notify

	for contact in frappe.get_all("Unit Occupant", filters={"parenttype": "Unit", "parent": doc.unit, "customer": doc.customer,
			"role": ["in", ["Primary Resident", "Deputy"]], "active_to": ["is", "not set"]}, pluck="contact"):
		if contact and not notify.is_former(contact):
			notify._enqueue("send_person_notice", key=key, company=doc.company, contact=contact, params=params, subject=subject,
				text=text, reference=(doc.doctype, f"{doc.name}:{key}"))


def _cleared(doc, status, line, **values):
	doc.db_set({"status": status, "clearance_line": line, **values})
	_tell_household(doc, "moveout_cleared", [doc.unit_address, _date(doc.expected_date)], "Your exit has been cleared",
		f"Estate update: the move-out from {doc.unit_address} expected on {_date(doc.expected_date)} has been "
		"cleared. The estate office will complete it.")


def landlord_clear(name: str):
	"""Portal only: the unit's owner ticks "Cleared for exit"."""
	if not name or not frappe.db.exists("Move Out Request", name):
		frappe.throw(_("You don't have access to this record."), frappe.PermissionError)
	doc = frappe.get_doc("Move Out Request", name, for_update=True)
	contact, _customer = landlord.require_owner_of(doc.unit)
	lifecycle.require(doc.company, CLEARANCE)
	if doc.status != AWAITING:
		frappe.throw(_("This request is not waiting for clearance."))
	who = _name(contact)
	_cleared(doc, CLEARED, f"Cleared by {who}, {format_datetime(now_datetime(), 'd MMM yyyy, h:mm a')}"[:140],
		cleared_by=frappe.session.user, cleared_on=now_datetime())
	doc.add_comment("Info", f"Cleared for exit by the landlord, {who}.")
	frappe.db.commit()


@frappe.whitelist()
def override(name: str, reason: str):
	"""Only the Estate President (not the Estate Administrator, not a System Manager as such)."""
	if frappe.session.user == "Administrator" or "Estate President" not in frappe.get_roles():
		frappe.throw(_("Only the Estate President can override a landlord's clearance."), frappe.PermissionError)
	doc = frappe.get_doc("Move Out Request", name, for_update=True)
	lifecycle.require(doc.company, OVERRIDE)
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("A reason is required."))
	if doc.status != AWAITING:
		frappe.throw(_("This request is not waiting for clearance."))
	_guard("Override landlord clearance", doc.unit, doc.customer)
	who, now = frappe.utils.get_fullname(frappe.session.user), now_datetime()
	_cleared(doc, OVERRIDDEN, f"Cleared by Estate President override: {who}, {format_datetime(now, 'd MMM yyyy, h:mm a')}, {reason}"[:140],
		override_by=frappe.session.user, override_on=now, override_reason=reason)
	frappe.get_doc("Unit", doc.unit).add_comment("Info", f"{doc.name}: landlord clearance overridden by {who}. Reason: {reason}")
	frappe.get_doc({"doctype": "Staff Action Log", "acted_by": frappe.session.user, "outcome": "Clearance override",
		"company": doc.company, "action": "Override landlord clearance", "customer": doc.customer,
		"reference_doctype": doc.doctype, "reference_name": doc.name, "detail": reason[:500]}).insert(ignore_permissions=True)
	owed = naira(max(transfers.net_balance(doc.customer, doc.company), 0))
	transfer = " Any balance still unpaid on the move-out date will be transferred to your account." if transfers.transfer_target(doc) else ""
	tell_owner(doc, "moveout_override_notice", [doc.unit_address, _date(doc.expected_date), owed], "A move-out was cleared by the Estate President",
		f"Estate notice: the move-out from {doc.unit_address} expected on {_date(doc.expected_date)} was cleared by the "
		f"Estate President. The household's outstanding balance is {owed}.{transfer}")
	frappe.db.commit()
	return doc.status


@services.job("move_out")
@_bulk_run
def remind_landlords():
	"""Daily: remind the landlord of each request still waiting, up to `landlord_reminder_max` times."""
	for name in frappe.get_all("Move Out Request", filters={"status": AWAITING}, pluck="name"):
		doc = frappe.get_doc("Move Out Request", name)
		if not lifecycle.is_enabled(doc.company, CLEARANCE) or str(doc.last_reminder_on or "") == today():
			continue
		if getdate(doc.initiated_on) == getdate(today()) or (doc.reminders_sent or 0) >= lifecycle.value(doc.company, "landlord_reminder_max"):
			continue
		_ask_landlord(doc, "moveout_clearance_request")
		doc.db_set({"reminders_sent": (doc.reminders_sent or 0) + 1, "last_reminder_on": today()}, update_modified=False)
		frappe.db.commit()


def clearance_switched_off(company: str):
	"""Requests already waiting move to Cleared; the landlord is not told."""
	for name in frappe.get_all("Move Out Request", filters={"company": company, "status": AWAITING}, pluck="name"):
		note = "Clearance switched off in Estate Settings"
		doc = frappe.get_doc("Move Out Request", name)
		doc.db_set({"status": CLEARED, "clearance_line": note})
		doc.add_comment("Info", note)


def awaiting_for_unit(unit: str) -> list:
	out = []
	for name in frappe.get_all("Move Out Request", filters={"unit": unit, "status": AWAITING}, pluck="name"):
		doc = frappe.get_doc("Move Out Request", name)
		if not lifecycle.is_enabled(doc.company, CLEARANCE):
			continue
		out.append(frappe._dict(name=name, person_name=doc.person_name, date=_date(doc.expected_date),
			balance=max(transfers.net_balance(doc.customer, doc.company), 0), transfer=bool(transfers.transfer_target(doc))))
	return out


@frappe.whitelist()
def awaiting_landlord_count():
	"""Number card "Move-outs awaiting landlord" (Estate Administrator and Estate President)."""
	count = 0
	if {"Estate Administrator", "Estate President", "System Manager"} & set(frappe.get_roles()):
		companies = [c for c in frappe.get_all("Company", pluck="name") if lifecycle.is_enabled(c, CLEARANCE)]
		count = frappe.db.count("Move Out Request", {"status": AWAITING, "company": ["in", companies or [""]]})
	return {"value": count, "fieldtype": "Int", "route": ["List", "Move Out Request"]}


def household_notice(customer: str):
	"""What the household's portal says about its own move-out, or None."""
	row = frappe.db.get_value("Move Out Request", {"customer": customer, "move_type": "Household", "status": ["!=", CANCELLED], "applied_on": ["is", "not set"]},
		["name", "status", "expected_date"], as_dict=True)
	return f"Move-out {row.name}: {row.status}, expected {format_date(row.expected_date, 'd MMM yyyy')}." if row else None


@frappe.whitelist()
def unit_state(unit_name: str) -> dict:
	"""Which actions the Unit form offers."""
	from estate_ops.access import hold
	from estate_ops.billing import arrival

	frappe.has_permission("Unit", "read", unit_name, throw=True)
	company, occupant = frappe.db.get_value("Unit", unit_name, ["company", "occupant"])
	current = hold.current(unit_name)
	owner = landlord.effective_owner(unit_name)
	return {
		"owner": {
			"name": (owner[0] and frappe.db.get_value("Customer", owner[0], "customer_name")) or (owner[1] and frappe.db.get_value("Contact", owner[1], "full_name")),
			"expected": not ownership.occupant_services_only(frappe.db.get_value("Unit", unit_name, "building")),
			"from_building": bool(any(owner)) and ownership.building_has_owner(frappe.db.get_value("Unit", unit_name, "building")),
		},
		"two_step": lifecycle.is_enabled(company, SWITCH),
		"access_hold": lifecycle.is_enabled(company, "enable_access_hold"),
		"hold": current and {"name": current.name, "status": current.status},
		"short_let": lifecycle.is_enabled(company, "enable_short_let"),
		"ownership": lifecycle.is_enabled(company, "enable_ownership_change"),
		"requests": [{"name": r.name, "status": r.status, "person": r.person_name} for r in open_requests(unit_name)],
		"arrival_grace": bool(occupant) and arrival.is_arrival_month(company, occupant, today()),
	}


# -- exit form ---------------------------------------------------------------------------------


def residence_length(company: str, contact: str, until) -> str:
	"""From the earliest day this person occupied any unit of the estate."""
	start = frappe.db.sql(
		"""select min(coalesce(uo.active_from, date(uo.creation))) from `tabUnit Occupant` uo join `tabUnit` u on u.name = uo.parent
		where uo.parenttype = 'Unit' and uo.contact = %s and u.company = %s""",
		(contact, company),
	)[0][0]
	if not start:
		return "Not recorded"
	gap = relativedelta(getdate(until), getdate(start))
	if gap.years < 0 or gap.months < 0:
		gap = relativedelta()
	return f"{gap.years} year{'' if gap.years == 1 else 's'}, {gap.months} month{'' if gap.months == 1 else 's'}"


def balance_line(customer: str) -> str:
	"""Debt owed on departure, net of any advance the household holds, when no money moves."""
	from estate_ops.billing.credit import credit

	if not customer:
		return "Nothing owed"
	owed = frappe.db.sql("select sum(outstanding_amount) from `tabSales Invoice` where customer = %s and docstatus = 1", customer)[0][0] or 0
	net = float(owed) - credit(customer)
	return f"Owed: {naira(net)}, left outstanding on the former resident's account" if net > 0 else "Nothing owed"


def _data_uri(content: bytes, mime: str) -> str:
	return f"data:{mime};base64,{base64.b64encode(content).decode()}"


def _qr(text: str) -> str:
	import pyqrcode

	buffer = io.BytesIO()
	pyqrcode.create(text, error="M").svg(buffer, scale=4, background="white")
	return _data_uri(buffer.getvalue(), "image/svg+xml")


def _logo(company: str):
	url = frappe.db.get_value("Company", company, "company_logo")
	name = url and frappe.db.get_value("File", {"file_url": url}, "name")
	if not name:
		return None
	mime = "image/png" if url.lower().endswith(".png") else "image/svg+xml" if url.lower().endswith(".svg") else "image/jpeg"
	content = frappe.get_doc("File", name).get_content()
	return _data_uri(content if isinstance(content, bytes) else content.encode(), mime)


_EXIT_HTML = """
<style>
	body { font-family: sans-serif; font-size: 11pt; }
	h1 { font-size: 18pt; margin: 0; } h2 { font-size: 12pt; margin: 16px 0 4px; }
	table { width: 100%; border-collapse: collapse; } td, th { border: 1px solid #999; padding: 5px 8px; text-align: left; vertical-align: top; }
	th { background: #eee; } .head td { border: 0; padding: 0; } .ref { font-size: 15pt; font-weight: bold; }
</style>
<table class="head"><tr>
	<td>{% if logo %}<img src="{{ logo }}" style="max-height:60px"><br>{% endif %}<h1>{{ estate }}</h1><div>Exit form (checkout pass)</div><div class="ref">{{ doc.name }}</div></td>
	<td style="text-align:right"><img src="{{ qr }}" style="width:120px;height:120px"><div>Guard: check {{ doc.name }} under "Cleared exits"</div></td>
</tr></table>
<h2>Moving out</h2>
<table>
	<tr><th style="width:35%">Name</th><td>{{ doc.person_name }} ({{ doc.person_role }})</td></tr>
	<tr><th>Unit</th><td>{{ doc.unit_address }}</td></tr>
	<tr><th>Phone</th><td>{{ phone or "Not recorded" }}</td></tr>
	<tr><th>Length of residence in the estate</th><td>{{ doc.residence_length }}</td></tr>
	<tr><th>Expected move-out date</th><td>{{ date }}</td></tr>
	<tr><th>Balance on departure</th><td>{{ doc.balance_line }}</td></tr>
	<tr><th>Landlord clearance</th><td>{{ doc.clearance_line }}</td></tr>
	<tr><th>Authorised by</th><td>{{ authorised }}, {{ authorised_on }}</td></tr>
</table>
{% if household %}
<h2>Dependants registered for the household</h2>
<table><tr><th>Name</th><th>Role</th><th>Phone</th></tr>
{% for p in dependants %}<tr><td>{{ p.person_name }}</td><td>{{ p.role }}</td><td>{{ p.phone or "" }}</td></tr>
{% else %}<tr><td colspan="3">None</td></tr>{% endfor %}
</table>
{% endif %}
"""


def exit_form_html(doc) -> str:
	return frappe.render_template(
		_EXIT_HTML,
		{
			"doc": doc,
			"estate": frappe.db.get_value("Company", doc.company, "company_name") or doc.company,
			"logo": _logo(doc.company),
			"qr": _qr(f"ESTAVO-EXIT:{doc.name}"),  # text, not an address: the gate page reads it
			"phone": next((p.phone for p in doc.people if p.contact == doc.contact), None),
			"household": doc.move_type == "Household",
			"dependants": [p for p in doc.people if p.contact != doc.contact],
			"date": format_date(doc.expected_date, "d MMMM yyyy"),
			"authorised": frappe.utils.get_fullname(doc.completed_by),
			"authorised_on": format_datetime(doc.completed_on, "d MMM yyyy, h:mm a"),
		},
	)


def exit_form_recipients(company: str) -> list:
	"""Enabled staff logins holding one of the configured roles. Never an auditor, a service account or Administrator."""
	roles = lifecycle.exit_form_roles(company)
	if not roles:
		return []
	users = frappe.db.sql(
		"""select distinct u.name, u.estate_company from `tabUser` u join `tabHas Role` r on r.parent = u.name and r.parenttype = 'User'
		where u.enabled = 1 and u.user_type = 'System User' and r.role in %(roles)s""",
		{"roles": tuple(roles)},
		as_dict=True,
	)
	barred = set(frappe.get_all("Has Role", filters={"parenttype": "User", "role": ["in", ["Auditor", "Payment Gateway Service"]]}, pluck="parent"))
	barred |= {"Administrator", "Guest"}
	return sorted(u.name for u in users if u.name not in barred and (not u.estate_company or u.estate_company == company))


def _issue_exit_form(name: str):
	"""Generate, attach and email the exit form. A failure never undoes the move-out: it is logged and can be retried."""
	doc = frappe.get_doc("Move Out Request", name)
	if not lifecycle.is_enabled(doc.company, "enable_exit_form") or doc.short_let:
		return None
	try:
		pdf = get_pdf(exit_form_html(doc), options={"page-size": "A4"})
		file = frappe.get_doc(
			{"doctype": "File", "file_name": f"{doc.name}.pdf", "attached_to_doctype": doc.doctype, "attached_to_name": doc.name,
			 "attached_to_field": "exit_form", "is_private": 1, "content": pdf}
		).insert(ignore_permissions=True)
		doc.db_set("exit_form", file.file_url)
		frappe.db.commit()
	except Exception:
		frappe.log_error(title="Exit form not generated", message=name)
		return None
	_email_exit_form(doc, pdf)
	return file.file_url


def _email_exit_form(doc, pdf: bytes):
	from estate_ops.whatsapp import notify

	refund = doc.credit_amount or (-transfers.net_balance(doc.customer, doc.company) if (doc.balance_line or "").startswith("Refund due") else 0)
	for user in exit_form_recipients(doc.company):
		try:
			frappe.sendmail(
				recipients=[user], subject=f"Move-out authorised: {doc.unit_address}" + (f" – refund due {naira(refund)}" if refund else ""),
				message=f"<p>The attached exit form {doc.name} was authorised for {frappe.utils.escape_html(doc.person_name)}.</p>",
				attachments=[{"fname": f"{doc.name}.pdf", "fcontent": pdf}], reference_doctype=doc.doctype, reference_name=doc.name,
			)
			notify._log("exit_form", "Sent", "Email", (doc.doctype, doc.name), None, user)
		except Exception:
			frappe.log_error(title="Exit form email not sent", message=f"{doc.name} / {user}")
	frappe.db.commit()


@frappe.whitelist()
def generate_exit_form(name: str):
	"""Retry, if the form could not be generated at completion."""
	_require_manager()
	doc = frappe.get_doc("Move Out Request", name)
	lifecycle.require(doc.company, "enable_exit_form")
	if doc.status != COMPLETED or doc.exit_form or doc.short_let:
		frappe.throw(_("An exit form is generated once, for a completed move-out."))
	if not _issue_exit_form(name):
		frappe.throw(_("The exit form could not be generated. See the Error Log."))
	return frappe.db.get_value("Move Out Request", name, "exit_form")
