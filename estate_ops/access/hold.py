"""Community access hold on a unit (move-in/out addendum §1).

A hold stops a household's access codes at a community's request, separately from billing suspension. The
access-code charge (Items marked `estate_access_code_charge`) is not billed for a month in which the unit is on hold
on the 1st. Billing is by whole month, never pro-rated: on Lift, if the month has no access-code invoice one is
raised for the full month, and codes come back only when it is paid ("Lifted – awaiting payment")."""

import frappe

from estate_ops import services
from frappe import _
from frappe.utils import add_months, flt, format_date, get_first_day, getdate, now_datetime, today

from estate_ops.portal import self_dealing
from estate_ops.utils import billing, lifecycle
from estate_ops.utils.address import unit_address
from estate_ops.utils.money import naira
from estate_ops.utils import ownership

ACTIVE, AWAITING, CLOSED = "Active", "Lifted – awaiting payment", "Closed"
MANAGERS = {"Estate Administrator", "System Manager"}
SWITCH = "enable_access_hold"
CANCEL_REASON = "Access hold"


def access_items() -> set:
	return set(frappe.get_all("Item", filters={"estate_access_code_charge": 1}, pluck="name"))


def current(unit: str):
	"""The open hold of a unit (active, or lifted and awaiting payment), or None."""
	return frappe.db.get_value(
		"Access Hold", {"unit": unit, "status": ["!=", CLOSED]}, ["name", "status", "requested_by", "company"], as_dict=True
	)


def refusal(unit: str) -> str | None:
	"""Why no code may be created or used for this unit, or None."""
	hold = current(unit)
	if not hold:
		return None
	if hold.status == ACTIVE:
		return f"Your access-code service is on hold at the request of {hold.requested_by}. Please contact them to restore it."
	owed = sum(flt(i.outstanding_amount) for i in _month_invoices(hold.name))
	return (f"Your access-code service will be restored once this month's {naira(owed)} access-code invoice is paid. "
		"Send PAY to pay now.")


def on_hold_on(unit: str, day):
	"""The hold in force on this day (placed on or before it and not yet lifted), or None."""
	rows = frappe.db.sql(
		"""select name from `tabAccess Hold` where unit = %(unit)s and date(placed_on) <= %(day)s
		and (lifted_on is null or date(lifted_on) > %(day)s) limit 1""",
		{"unit": unit, "day": getdate(day)},
	)
	return rows[0][0] if rows else None


def note_month_not_billed(name: str, month):
	months = [m for m in (frappe.db.get_value("Access Hold", name, "months_not_billed") or "").split(", ") if m]
	label = getdate(month).strftime("%b %Y")
	if label not in months:
		frappe.db.set_value("Access Hold", name, "months_not_billed", ", ".join(months + [label]))


def lift_invoice_exists(unit: str, month) -> bool:
	return bool(frappe.db.exists("Sales Invoice", {"unit": unit, "billing_month": get_first_day(month), "docstatus": 1,
		"is_return": 0, "estate_access_hold": ["is", "set"]}))


def _access_lines(unit_doc) -> list:
	from estate_ops.billing.monthly import fee_lines

	if not frappe.db.exists("Estate Settings", unit_doc.company):
		return []
	items = access_items()
	return [line for line in fee_lines(unit_doc, frappe.get_doc("Estate Settings", unit_doc.company)) if line["item"] in items]


def _access_invoices(unit: str, month, customers) -> list:
	items = access_items()
	if not items or not customers:
		return []
	return frappe.db.sql(
		"""select distinct si.name, si.outstanding_amount from `tabSales Invoice` si
		join `tabSales Invoice Item` i on i.parent = si.name
		where si.unit = %(unit)s and si.billing_month = %(month)s and si.docstatus = 1 and si.is_return = 0
		and si.customer in %(customers)s and i.item_code in %(items)s""",
		{"unit": unit, "month": get_first_day(month), "customers": tuple(customers), "items": tuple(items)},
		as_dict=True,
	)


def _payers(unit_doc) -> dict:
	"""{customer: [access lines]} billed for this unit."""
	groups = {}
	for line in _access_lines(unit_doc):
		customer = billing.billed_customer(unit_doc.name, line["billed_party"])
		if customer:
			groups.setdefault(customer, []).append(line)
	return groups


def _month_invoices(name: str) -> list:
	"""The access-code invoices of the month the hold was lifted in: all must be paid."""
	hold = frappe.db.get_value("Access Hold", name, ["unit", "lifted_on"], as_dict=True)
	unit = frappe.get_doc("Unit", hold.unit)
	return _access_invoices(unit.name, hold.lifted_on, list(_payers(unit)))


def _require_manager(unit_doc, action):
	if not MANAGERS & set(frappe.get_roles()):
		frappe.throw(_("Access holds are an Estate Administrator action."), frappe.PermissionError)
	lifecycle.require(unit_doc.company, SWITCH)
	self_dealing.check(action, [unit_doc.occupant, ownership.effective_of(unit_doc)[0]], "Unit", unit_doc.name)


@frappe.whitelist()
def place(unit: str, hold_reason: str, requested_by: str, request_date: str = None, note: str = ""):
	from estate_ops.access.service import cancel_unit_codes

	doc = frappe.get_doc("Unit", unit, for_update=True)
	_require_manager(doc, "Place access hold")
	requested_by = (requested_by or "").strip()
	if not requested_by:
		frappe.throw(_("Say who asked for the hold."))
	existing = current(unit)
	if existing and existing.status == ACTIVE:
		frappe.throw(_("This unit is already on access hold."))
	if existing:
		_close(existing.name, "Replaced by a new hold")
	record = frappe.get_doc(
		{
			"doctype": "Access Hold", "company": doc.company, "unit": unit, "customer": doc.occupant,
			"block": frappe.db.get_value("Building", doc.building, "block"), "status": ACTIVE, "hold_reason": hold_reason,
			"requested_by": requested_by[:140], "request_date": request_date or today(), "note": note,
			"placed_by": frappe.session.user, "placed_on": now_datetime(),
		}
	).insert(ignore_permissions=True)
	record.db_set("codes_cancelled", cancel_unit_codes(unit, CANCEL_REASON))
	doc.add_comment("Info", f"Access hold {record.name} placed at the request of {requested_by}.")
	_tell(record.name, "access_hold")
	frappe.db.commit()
	return {"name": record.name, "codes_cancelled": record.codes_cancelled}


@frappe.whitelist()
def lift(unit: str, reason: str):
	"""Lift the hold. Codes come back at once unless this month's access-code charge still has to be paid."""
	doc = frappe.get_doc("Unit", unit, for_update=True)
	_require_manager(doc, "Lift access hold")
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("A reason is required."))
	hold = current(unit)
	if not hold or hold.status != ACTIVE:
		frappe.throw(_("This unit is not on access hold."))
	frappe.db.set_value("Access Hold", hold.name, {"lifted_by": frappe.session.user, "lifted_on": now_datetime(), "lift_reason": reason})
	doc.add_comment("Info", f"Access hold {hold.name} lifted. Reason: {reason}")
	status = _bill_lift_month(hold.name, doc)
	frappe.db.commit()
	return {"name": hold.name, "status": status, "message": refusal(unit)}


def _bill_lift_month(name, unit_doc) -> str:
	from estate_ops.billing import arrival, monthly
	from estate_ops.billing import credit as credit_mod
	from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

	month = get_first_day(today())
	payers = _payers(unit_doc)
	existing = _access_invoices(unit_doc.name, month, list(payers))
	if not existing:
		note = None
		if not int(get_setting(unit_doc.company, "billing_enabled") or 0):
			note = "Billing is not switched on: nothing to pay"
		elif not payers:
			note = "No access-code charge for this unit"
		elif unit_doc.occupant and arrival.is_arrival_month(unit_doc.company, unit_doc.occupant, month):
			note = "Arrival grace: nothing to pay this month"
		if note:
			_close(name, note, restored=True)
			_tell(name, "access_hold_lifted")
			return CLOSED
		for customer, lines in payers.items():
			invoice = monthly.make_invoice(unit_doc.company, unit_doc, customer, "Estate", lines, month, add_months(month, 1),
				posting_date=today(), access_hold=name)
			frappe.db.set_value("Access Hold", name, "lift_invoice", invoice.name)
		for customer in payers:
			credit_mod.apply_credit(customer, unit_doc.company)
	else:
		frappe.db.set_value("Access Hold", name, "lift_invoice", existing[0].name)
	frappe.db.set_value("Access Hold", name, "status", AWAITING)
	if try_restore(name):
		return CLOSED
	_tell(name, "access_hold_payment")
	return AWAITING


def _close(name, note, restored=False):
	values = {"status": CLOSED, "closing_note": note}
	if restored:
		values["restored_on"] = now_datetime()
	if not frappe.db.get_value("Access Hold", name, "lifted_on"):
		values.update({"lifted_on": now_datetime(), "lifted_by": frappe.session.user, "lift_reason": note})
	frappe.db.set_value("Access Hold", name, values)


def try_restore(name: str) -> bool:
	"""Close a lifted hold once the month's access-code invoice is fully paid. Safe to call at any time."""
	if frappe.db.get_value("Access Hold", name, "status", for_update=True) != AWAITING:
		return False
	invoices = _month_invoices(name)
	if not invoices or any(flt(i.outstanding_amount) > 0 for i in invoices):
		return False
	_close(name, "Access-code invoice paid", restored=True)
	_tell(name, "access_hold_lifted")
	return True


@services.job("access_codes")
def restore_paid():
	"""Every 5 minutes: the safety net behind the payment hooks (e.g. credit applied by reconciliation)."""
	for name in frappe.get_all("Access Hold", filters={"status": AWAITING}, pluck="name"):
		try:
			try_restore(name)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="Access hold restore failed", message=name)


def _restore_after_posting():
	for name in frappe.get_all("Access Hold", filters={"status": AWAITING}, pluck="name"):
		frappe.db.savepoint("access_hold")
		try:
			try_restore(name)
		except Exception:
			frappe.db.rollback(save_point="access_hold")  # never fail the payment; the 5-minute job retries
			frappe.log_error(title="Access hold restore failed", message=name)


def on_payment(doc, method=None):
	"""Payment Entry submitted: a Paystack event, the missed-payment check or a manual entry."""
	if doc.party_type == "Customer":
		_restore_after_posting()


def on_journal_entry(doc, method=None):
	if any(row.party_type == "Customer" for row in doc.get("accounts") or []):
		_restore_after_posting()


def close_for_move_out(unit: str):
	"""The household is leaving: its hold does not pass to whoever comes next."""
	hold = current(unit)
	if hold:
		_close(hold.name, "Household moved out")


# -- telling the household --------------------------------------------------------------------


def _messages(key, address, record) -> tuple:
	if key == "access_hold":
		return ([address, record.requested_by], "Your access-code service is on hold",
			f"Estate notice: the access-code service for {address} has been placed on hold at the request of "
			f"{record.requested_by}. Please contact them to restore it.")
	if key == "access_hold_payment":
		owed = naira(sum(flt(i.outstanding_amount) for i in _month_invoices(record.name)))
		return ([address, owed], "Access-code hold lifted: payment needed",
			f"Estate update: the hold on the access-code service for {address} has been lifted. The service will "
			f"be restored once this month's access-code invoice of {owed} is paid. Send PAY to pay now.")
	lifted = format_date(record.lifted_on or now_datetime(), "d MMM yyyy")
	return ([address, lifted], "The access hold on your unit was lifted",
		f"Estate account update: the access hold on {address} was lifted on {lifted}. The gate entry service for this "
		"unit is active again. Passes cancelled during the hold remain cancelled.")


def _tell(name: str, key: str):
	"""The Primary Resident and the Deputy (WhatsApp template, email fallback). Set off by a person, so not held by
	the notifications master switch."""
	from estate_ops.whatsapp import notify

	record = frappe.get_doc("Access Hold", name)
	address = unit_address(record.unit)
	params, subject, text = _messages(key, address, record)
	for contact in frappe.get_all("Unit Occupant", filters={"parenttype": "Unit", "parent": record.unit,
			"role": ["in", ["Primary Resident", "Deputy"]], "active_to": ["is", "not set"]}, pluck="contact"):
		if contact and not notify.is_former(contact):
			notify._enqueue("send_person_notice", key=key, company=record.company, contact=contact, params=params,
				subject=subject, text=text, reference=("Access Hold", name))
