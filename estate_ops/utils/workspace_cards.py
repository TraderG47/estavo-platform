"""Number-card methods for the Kingsbay Estate workspace (counts of units by account status)."""

import frappe

from estate_ops.utils.account_status import get_customer_account_status


def _count(status):
	n = 0
	for unit in frappe.get_all("Unit", filters={"status": "Occupied", "occupant": ["is", "set"]}, fields=["name", "occupant"]):
		if get_customer_account_status(unit.occupant, unit.name)["status"] == status:
			n += 1
	return n


@frappe.whitelist()
def units_in_grace():
	return {"value": _count("Grace"), "fieldtype": "Int", "route": ["List", "Unit"]}


@frappe.whitelist()
def messages_without_template():
	"""How many messages the estate sends with a WhatsApp template that Estate Settings does not name (they are dropped and
	logged as Skipped until it is set). Opens the Estate Settings of the first estate that has some."""
	from estate_ops.whatsapp.notify import messages_without_template as missing

	total, first = 0, None
	for company in frappe.get_all("Estate Settings", pluck="name"):
		count = len(missing(company))
		total += count
		first = first or (company if count else None)
	out = {"value": total, "fieldtype": "Int"}
	if first:
		out["route"] = ["Form", "Estate Settings", first]
	return out


@frappe.whitelist()
def units_suspended():
	return {"value": _count("Suspended"), "fieldtype": "Int", "route": ["List", "Unit Suspension"]}


# --- Estate Accountant cards (money; whole-estate totals, LAWMA kept apart) -------------

from frappe.utils import flt, get_first_day, get_last_day, today  # noqa: E402


def _money(value, route=None):
	out = {"value": flt(value), "fieldtype": "Currency"}
	if route:
		out["route"] = route
	return out


def _scalar(query, *args):
	return flt(frappe.db.sql(query, args)[0][0])


@frappe.whitelist()
def billed_this_month():
	return _money(
		_scalar(
			"select sum(base_grand_total) from `tabSales Invoice` where docstatus = 1 and is_return = 0 and posting_date between %s and %s",
			get_first_day(today()), get_last_day(today()),
		),
		["List", "Sales Invoice"],
	)


@frappe.whitelist()
def collected_this_month():
	return _money(
		_scalar(
			"""select sum(base_paid_amount) from `tabPayment Entry` where docstatus = 1 and payment_type = 'Receive'
			and party_type = 'Customer' and posting_date between %s and %s""",
			get_first_day(today()), get_last_day(today()),
		),
		["List", "Payment Entry"],
	)


@frappe.whitelist()
def outstanding_estate_charges():
	return _money(
		_scalar("select sum(outstanding_amount) from `tabSales Invoice` where docstatus = 1 and outstanding_amount > 0 and ifnull(charge_kind, '') != 'LAWMA'"),
		["List", "Sales Invoice"],
	)


def _lawma_off():
	"""The value of a LAWMA card while LAWMA is switched off (any estate on the site still has it on -> None)."""
	from estate_ops.estate_ops.doctype.estate_settings.estate_settings import lawma_enabled

	companies = frappe.get_all("Company", pluck="name")
	if companies and not any(lawma_enabled(c) for c in companies):
		return {"value": "LAWMA is switched off", "fieldtype": "Data"}
	return None


@frappe.whitelist()
def outstanding_lawma():
	if (off := _lawma_off()):
		return off
	return _money(
		_scalar("select sum(outstanding_amount) from `tabSales Invoice` where docstatus = 1 and outstanding_amount > 0 and charge_kind = 'LAWMA'"),
		["List", "Sales Invoice"],
	)


@frappe.whitelist()
def credit_held():
	"""Unallocated advances held for residents."""
	return _money(
		_scalar("select sum(unallocated_amount) from `tabPayment Entry` where docstatus = 1 and payment_type = 'Receive' and party_type = 'Customer'"),
		["List", "Payment Entry"],
	)


@frappe.whitelist()
def lawma_owed_to_lawma():
	"""Balance of the 'LAWMA Fees Payable' liability account: collected for LAWMA and not yet paid over."""
	if (off := _lawma_off()):
		return off
	return _money(
		_scalar(
			"""select sum(credit - debit) from `tabGL Entry` where is_cancelled = 0
			and account in (select name from tabAccount where account_name = 'LAWMA Fees Payable')"""
		)
	)


@frappe.whitelist()
def gateway_transactions_today():
	"""Online payment sessions started today (any status)."""
	return {"value": frappe.db.count("Gateway Transaction", {"creation": [">=", today()]}), "fieldtype": "Int", "route": ["List", "Gateway Transaction"]}


@frappe.whitelist()
def paystack_clearing_balance():
	"""Money Paystack holds for the estate that has not yet been settled to the bank: the Paystack Clearing accounts, live
	("Paystack Clearing"), test ("Paystack Clearing (Test)") and any named after a label."""
	return _money(
		_scalar(
			"""select sum(debit - credit) from `tabGL Entry` where is_cancelled = 0
			and account in (select name from tabAccount where account_name = 'Paystack Clearing' or account_name like 'Paystack Clearing (%%)')"""
		)
	)


@frappe.whitelist()
def squad_clearing_balance():
	"""Money Squad holds for the estate that has not yet been settled to the bank: every Squad Clearing account, live
	("Squad Clearing"), sandbox ("Squad Clearing (Sandbox)") and any named after a label ("Squad Clearing (<label>)")."""
	return _money(
		_scalar(
			"""select sum(debit - credit) from `tabGL Entry` where is_cancelled = 0
			and account in (select name from tabAccount where account_name = 'Squad Clearing' or account_name like 'Squad Clearing (%%)')"""
		)
	)
