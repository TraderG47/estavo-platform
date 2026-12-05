"""Two-step move-out (move-in/out addendum §3): Initiate, then Complete, recorded on a Move Out Request, with the exit
form. Landlord clearance, debt transfer and refunds are later phases and switched off; a request that would need a
landlord's clearance waits for it, and Complete is refused until the request is cleared."""

import base64
import io

import frappe
from dateutil.relativedelta import relativedelta
from frappe import _
from frappe.utils import format_date, format_datetime, getdate, now_datetime, today
from frappe.utils.pdf import get_pdf

from estate_ops.portal import archive, self_dealing
from estate_ops.utils import lifecycle
from estate_ops.utils.address import unit_address
from estate_ops.utils.money import naira

SWITCH = "enable_two_step_moveout"
AWAITING, CLEARED, OVERRIDDEN = "Awaiting landlord clearance", "Cleared", "Cleared by override"
COMPLETED, CANCELLED = "Completed", "Cancelled"


def _require_manager():
	if not archive.MOVE_OUT_ROLES & set(frappe.get_roles()):
		frappe.throw(_("Move-out is an Estate Manager action."), frappe.PermissionError)


def _guard(action, unit_name, customer):
	owner = frappe.db.get_value("Unit", unit_name, "owner_customer")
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
	block, exempt = _block(unit)
	if exempt:
		return CLEARED, f"Not required ({block})"
	if unit.owner_occupied:
		return CLEARED, "Owner-occupier"
	if not lifecycle.is_enabled(unit.company, "enable_landlord_clearance"):
		return CLEARED, "Not required (landlord clearance switched off)"
	if not unit.owner_customer:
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
			"initiated_by": frappe.session.user, "initiated_on": now_datetime(),
		}
	)
	_set_people(doc, unit, row)
	doc.insert(ignore_permissions=True)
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
	doc.balance_line = balance_line(doc.customer) if doc.move_type == "Household" else "Not applicable (single member)"


def record_single_step(unit, row):
	"""The one-step Archive / Move Out (two-step switched off), recorded so that it too has an exit form."""
	household = bool(row.is_primary)
	doc = frappe.get_doc(
		{
			"doctype": "Move Out Request", "company": unit.company, "unit": unit.name, "unit_address": unit_address(unit.name),
			"contact": row.contact, "person_name": _name(row.contact), "person_role": row.role, "occupant_row": row.name,
			"customer": row.customer, "move_type": "Household" if household else "Single member", "expected_date": today(),
			"clearance_line": _single_step_clearance(unit, household),
			"initiated_by": frappe.session.user, "initiated_on": now_datetime(),
		}
	)
	_set_people(doc, unit, row)
	_finish(doc, unit)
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
	doc.db_set("applied_on", now_datetime())
	return True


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
	return {
		"two_step": lifecycle.is_enabled(company, SWITCH),
		"access_hold": lifecycle.is_enabled(company, "enable_access_hold"),
		"hold": current and {"name": current.name, "status": current.status},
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
	"""Debt owed on departure, net of any advance the household holds. (Refunds are a later phase: no refund line.)"""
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
			"qr": _qr(frappe.utils.get_url(f"/gate?exit={doc.name}")),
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
	barred = set(frappe.get_all("Has Role", filters={"parenttype": "User", "role": ["in", ["Estate Auditor", "Payment Gateway Service"]]}, pluck="parent"))
	barred |= {"Administrator", "Guest"}
	return sorted(u.name for u in users if u.name not in barred and (not u.estate_company or u.estate_company == company))


def _issue_exit_form(name: str):
	"""Generate, attach and email the exit form. A failure never undoes the move-out: it is logged and can be retried."""
	doc = frappe.get_doc("Move Out Request", name)
	if not lifecycle.is_enabled(doc.company, "enable_exit_form"):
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

	for user in exit_form_recipients(doc.company):
		try:
			frappe.sendmail(
				recipients=[user], subject=f"Move-out authorised: {doc.unit_address}",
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
	if doc.status != COMPLETED or doc.exit_form:
		frappe.throw(_("An exit form is generated once, for a completed move-out."))
	if not _issue_exit_form(name):
		frappe.throw(_("The exit form could not be generated. See the Error Log."))
	return frappe.db.get_value("Move Out Request", name, "exit_form")
