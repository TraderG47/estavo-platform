"""Shared context for the resident pages under /my-estate."""

import frappe
from frappe.utils import today

from estate_ops.billing import credit as credit_mod
from estate_ops.portal.context import get_portal_customer, is_primary_occupant
from estate_ops.utils.account_status import unit_of_customer
from estate_ops.utils.address import unit_address
from estate_ops.utils.money import naira

# The resident menu, in this order (also drives the navbar).
MENU = [
	("My Estate", "/my-estate"),
	("My Home", "/my-estate/home"),
	("Household", "/my-estate/household"),
	("Invoices", "/my-estate/invoices"),
	("Payments & Receipts", "/my-estate/payments"),
	("Statement", "/my-estate/statement"),
	("Access Codes", "/my-estate/access-codes"),
	("Issues", "/my-estate/issues"),
	("Profile", "/my-estate/profile"),
	("Log out", "/logout"),
]


def company_and_settings(customer):
	company_name = frappe.db.get_value("Unit", {"owner_customer": customer}, "company") or frappe.db.get_value(
		"Unit", {"occupant": customer}, "company"
	)
	if not company_name:
		return None, None
	company = frappe.get_cached_doc("Company", company_name)
	settings = frappe.get_cached_doc("Estate Settings", company_name) if frappe.db.exists("Estate Settings", company_name) else None
	return company, settings


def resident_context(context):
	contact, customer = get_portal_customer()
	context.no_cache = 1
	context.contact, context.customer = contact, customer
	context.customer_name = frappe.db.get_value("Customer", customer, "customer_name")
	context.is_primary_occupant = is_primary_occupant(contact, customer)
	context.company, context.estate_settings = company_and_settings(customer)
	context.unit = unit_of_customer(customer)
	context.unit_address = unit_address(context.unit) if context.unit else ""
	return context


def codes_data(unit):
	from estate_ops.access import service

	if not unit:
		return {"active_codes": [], "code_history": []}
	service.expire_codes()
	rows = frappe.get_all(
		"Access Code", filters={"unit": unit},
		fields=["name", "code", "visitor", "code_type", "status", "valid_to", "max_uses", "uses_count", "cancel_reason"],
		order_by="valid_to desc", limit=40,
	)
	active, history = [], []
	for row in rows:
		if row.status == "Active":
			row.time_left = service.time_left_text(row.valid_to)
			row.uses_left = row.max_uses - row.uses_count if row.code_type == "Special" else None
			active.append(row)
		else:
			history.append(row)
	return {"active_codes": active, "code_history": history[:15]}


def household_data(unit):
	from estate_ops.access import household

	if not unit:
		return []
	members = household.active_members(unit)
	for m in members:
		m.phone = household.mask_phone(m.mobile_no or "")
	return members


def home_data(customer, unit):
	if not unit:
		return {}
	u = frappe.db.get_value("Unit", unit, ["unit_type", "building", "owner_customer", "owner_occupied"], as_dict=True)
	building = frappe.db.get_value("Building", u.building, ["building_name", "building_type"], as_dict=True) if u.building else None
	return {
		"unit_type": u.unit_type,
		"building": building,
		"owner_name": frappe.db.get_value("Customer", u.owner_customer, "customer_name") if u.owner_customer else None,
		"owner_occupied": u.owner_occupied,
	}


def pay_screen(customer):
	"""Everything the amount screen needs (used by /my-estate/pay and a pay link)."""
	from estate_ops.portal import accounts

	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"customer": customer, "docstatus": 1, "outstanding_amount": [">", 0]},
		fields=["name", "posting_date", "due_date", "outstanding_amount"],
		order_by="due_date asc",
	)
	owed = sum(i.outstanding_amount for i in invoices)
	monthly = credit_mod.monthly_total(customer)
	choices = [{"label": f"{n} month" + ("s" if n > 1 else ""), "amount": round(monthly * n)} for n in (1, 3, 6, 12)] if monthly > 0 else []
	from estate_ops.portal.credit_view import credit_line

	return {
		"invoices": invoices, "owed": owed, "outstanding": owed, "monthly": monthly, "choices": choices,
		"credit_text": credit_line(customer), "payment": accounts.payment_instructions(customer),
	}
