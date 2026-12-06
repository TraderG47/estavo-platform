"""Account status in calendar months (spec §2). One shared function: STATUS,
access codes, the portal, escalation and the suspension jobs all use it.

* Every charge has a due date (monthly charges: the 1st of the following month).
* A unit is **late** when it owes `late_after_months` (Kingsbay: 3) distinct months
  of bills: unpaid, with `due_date <= today`. LAWMA invoices are left out entirely.
  January's bill is due 1 Feb; unpaid on 1 April, with February and March also due,
  that is three months, so the unit is Suspended from 1 April.
* Counting is per Unit and per billed account: invoices carry the `unit`, and only
  invoices to the unit's own Customer count. A tenant's unit is never suspended by
  the landlord's owner-billed charges (those are on the landlord's Customer); an
  owner-occupier's single account counts everything billed to it for that unit.
* Once suspended, the unit stays suspended until the payments made since then reach
  `reactivation_min_percent` of what it owed at that moment (a persisted
  Unit Suspension record). After a restore the rule is not re-applied until the next
  1st of the month.
* Status is not stored; it is computed from the ledger and the suspension record,
  never from Customer.disabled.
"""

import frappe
from frappe.utils import add_months, date_diff, flt, get_first_day, getdate, today

from estate_ops.billing import transfers
from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting


def month_label(date) -> str:
	return getdate(date).strftime("%B %Y")


def owed_invoices(customer, unit=None, as_of=None):
	"""Unpaid estate (non-LAWMA) invoices already due: [{name, due_date, outstanding, company}]."""
	conditions = ["customer = %(c)s", "docstatus = 1", "is_return = 0", "outstanding_amount > 0", "due_date <= %(d)s",
		"ifnull(charge_kind, '') != 'LAWMA'"]
	values = {"c": customer, "d": as_of or today()}
	if unit:
		conditions.append("unit = %(u)s")
		values["u"] = unit
	rows = frappe.db.sql(
		f"select name, company, due_date, outstanding_amount as outstanding from `tabSales Invoice` where {' and '.join(conditions)} order by due_date, name",
		values,
		as_dict=True,
	)
	debts = [frappe._dict(name=d.name, company=d.company, due_date=d.due_date, outstanding=d.outstanding_amount)
		for d in transfers.open_debts(customer, unit=unit) if d.due_date <= getdate(as_of or today())]
	return sorted(list(rows) + debts, key=lambda r: (getdate(r.due_date), r.name)) if debts else rows


def open_suspension(unit):
	if not unit:
		return None
	return frappe.db.get_value(
		"Unit Suspension", {"unit": unit, "status": "Active"}, ["name", "suspended_on", "required_payment", "customer"], as_dict=True
	)


def paid_since(customer, unit, since) -> float:
	"""Payments applied to the unit's estate invoices since `since` (posting date >= since)."""
	by_journal = frappe.db.sql(
		"""select sum(per.allocated_amount) from `tabPayment Entry Reference` per
		join `tabPayment Entry` pe on pe.name = per.parent
		join `tabMove Out Request` m on m.debt_journal_entry = per.reference_name
		where per.reference_doctype = 'Journal Entry' and pe.docstatus = 1 and pe.posting_date >= %s
			and pe.party = %s and m.unit = %s""",
		(since, customer, unit),
	)[0][0]
	return flt(by_journal) + flt(
		frappe.db.sql(
			"""
			select sum(per.allocated_amount)
			from `tabPayment Entry Reference` per
			join `tabPayment Entry` pe on pe.name = per.parent
			join `tabSales Invoice` si on si.name = per.reference_name
			where per.reference_doctype = 'Sales Invoice' and pe.docstatus = 1 and pe.posting_date >= %s
				and si.customer = %s and si.unit = %s and ifnull(si.charge_kind, '') != 'LAWMA'
			""",
			(since, customer, unit),
		)[0][0]
	)


def recovered(suspension, customer, unit) -> bool:
	return paid_since(customer, unit, suspension.suspended_on) >= flt(suspension.required_payment) - 0.005


def restored_this_month(unit) -> bool:
	return bool(
		unit
		and frappe.db.exists("Unit Suspension", {"unit": unit, "status": "Restored", "restored_on": [">=", get_first_day(today())]})
	)


def suspension_date(owed, late_after) -> object:
	"""The date the unit becomes late if nothing more is paid, assuming a new bill falls
	due on the 1st of each coming month (None if already late)."""
	months = sorted({get_first_day(r.due_date) for r in owed})
	if not months or len(months) >= late_after:
		return None
	return add_months(months[-1], late_after - len(months))


def get_customer_account_status(customer, unit=None):
	"""Returns {"status": "Active"|"Grace"|"Suspended", "months_owed", "owed": [{month, due_date, amount}],
	"total_owed", "suspends_on", "oldest_overdue_invoice", "days_overdue", "late_after", "suspension"}."""
	blank = {"months_owed": 0, "owed": [], "total_owed": 0, "suspends_on": None, "oldest_overdue_invoice": None,
		"days_overdue": None, "late_after": None, "suspension": None}
	override = frappe.db.get_value("Customer", customer, "estate_status_override")
	if override == "Force Active":
		return {**blank, "status": "Active"}
	if override == "Force Suspended":
		return {**blank, "status": "Suspended"}

	rows = owed_invoices(customer, unit)
	company = rows[0].company if rows else (frappe.db.get_value("Unit", unit, "company") if unit else None)
	late_after = int(get_setting(company, "late_after_months") or 3) if company else 3
	by_month = {}
	for r in rows:
		key = get_first_day(r.due_date)
		entry = by_month.setdefault(key, {"month": month_label(r.due_date), "due_date": key, "amount": 0.0})
		entry["amount"] += flt(r.outstanding)
	owed = [by_month[k] for k in sorted(by_month)]
	suspension = open_suspension(unit)

	if suspension:
		suspended = not recovered(suspension, customer, unit)
	else:
		suspended = len(owed) >= late_after and not restored_this_month(unit)
	status = "Suspended" if suspended else ("Grace" if owed else "Active")
	oldest = rows[0] if rows else None
	return {
		"status": status,
		"months_owed": len(owed),
		"owed": owed,
		"total_owed": sum(e["amount"] for e in owed),
		"suspends_on": None if suspended else suspension_date(rows, late_after),
		"oldest_overdue_invoice": oldest.name if oldest else None,
		"days_overdue": date_diff(today(), oldest.due_date) if oldest else None,
		"late_after": late_after,
		"suspension": suspension.name if suspension else None,
	}


def unit_of_customer(customer):
	"""The unit this Customer lives in (their occupied unit), for callers that only have
	a Customer. None if they don't occupy one."""
	return frappe.db.get_value("Unit", {"occupant": customer}, "name")
