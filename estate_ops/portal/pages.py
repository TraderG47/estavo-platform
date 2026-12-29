"""Shared context for the resident pages under /my-estate."""

import frappe

from estate_ops import branding
from frappe.utils import today

from estate_ops.billing import credit as credit_mod
from estate_ops.billing import transfers
from estate_ops.portal.context import get_portal_customer, is_primary_occupant
from estate_ops.utils.account_status import unit_of_customer
from estate_ops.utils.address import unit_address
from estate_ops.utils.money import naira
from estate_ops.utils import ownership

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
	("Notices", "/my-estate/notices"),
	("Profile", "/my-estate/profile"),
	("Log out", "/logout"),
]


def company_and_settings(customer):
	owns = ownership.owned(customer=customer)
	company_name = (owns[0].company if owns else None) or frappe.db.get_value("Unit", {"occupant": customer}, "company")
	if not company_name:
		return None, None
	company = frappe.get_cached_doc("Company", company_name)
	settings = frappe.get_cached_doc("Estate Settings", company_name) if frappe.db.exists("Estate Settings", company_name) else None
	return company, settings


def resident_context(context):
	from estate_ops.portal import landlord

	owns = bool(landlord.units_for_user()) if frappe.session.user != "Guest" else False
	try:
		contact, customer = get_portal_customer()
	except frappe.PermissionError:
		if owns:  # a landlord with no home here has only their properties
			redirect("/my-estate/properties")
		raise
	context.no_cache = 1
	context.contact, context.customer = contact, customer
	context.customer_name = frappe.db.get_value("Customer", customer, "customer_name")
	context.is_primary_occupant = is_primary_occupant(contact, customer)
	from estate_ops.access.service import get_occupancy

	occ = get_occupancy(contact, customer)
	context.is_deputy = bool(occ and occ.role == "Deputy")
	context.is_key_resident = True  # get_portal_customer only lets the Primary Resident or the Deputy in
	context.flash = pop_flash()
	context.csrf_token = frappe.local.session.data.get("csrf_token") if frappe.local.session.data else None
	context.company, context.estate_settings = company_and_settings(customer)
	context.unit = unit_of_customer(customer)
	context.unit_address = unit_address(context.unit) if context.unit else ""
	return context


def flash(message, kind="ok"):
	"""A one-shot message for the next page this resident opens (after a form post)."""
	frappe.cache.set_value(f"estate_flash:{frappe.session.user}", {"text": message, "kind": kind}, expires_in_sec=120)


def pop_flash():
	key = f"estate_flash:{frappe.session.user}"
	value = frappe.cache.get_value(key)
	if value:
		frappe.cache.delete_value(key)
	return value


def redirect(url):
	frappe.local.flags.redirect_location = url
	raise frappe.Redirect


def is_post():
	return bool(frappe.request and frappe.request.method == "POST")


def codes_data(unit, contact=None, customer=None, code_type=None, final=None):
	"""The one query behind My Estate and the Access Codes page: this household's codes,
	limited to what this person may see (the Primary Resident and the Deputy see every
	code of the unit; anyone else only the codes they created). Active codes plus the last
	4 weeks of history, optionally filtered by type and final status."""
	from estate_ops.access import history, service

	if not unit:
		return {"active_codes": [], "code_history": []}
	service.expire_codes()
	occ = service.get_occupancy(contact, customer) if contact else None
	own_only = contact if (contact and not service.is_key(occ)) else None
	start, _end = history.weeks_window(4)
	rows = history.collect(unit=unit, requested_by=own_only, from_datetime=start)
	active, past = [], []
	for r in rows:
		if r["final_status"] == "Still active":
			r["time_left"] = service.time_left_text(r["valid_until"])
			r["uses_left"] = r["max_uses"] - r["uses_count"] if r["code_type"] == "Special" else None
			active.append(r)
		else:
			past.append(r)
	active.sort(key=lambda r: r["valid_until"])
	if code_type:
		past = [r for r in past if r["code_type"] == code_type]
	if final:
		past = [r for r in past if r["final_status"] == final]
	return {"active_codes": active, "code_history": past}


def code_forms(contact, customer):
	"""What the create forms offer this person: Standard validities from Estate Settings, and
	the Special form only to someone who holds special-code rights (and may use them now)."""
	from estate_ops.access import service

	occ = service.get_occupancy(contact, customer)
	if not occ:
		return {"can_standard": False}
	presets = service.standard_validity_presets(occ.company)
	default = service.standard_default_validity(occ.company)
	refusal = service.refusal_for_creating(occ)
	out = {
		"can_standard": refusal is None,
		"standard_refusal": refusal,
		"validities": [{"minutes": m, "label": service.format_minutes(m), "default": m == default} for m in presets],
		"can_special": bool(occ.can_generate_special_codes) and service.refusal_for_creating(occ, special=True) is None,
	}
	if out["can_special"]:
		from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

		out["special_max_uses"] = int(get_setting(occ.company, "special_code_max_uses"))
		out["special_max_days"] = int(get_setting(occ.company, "special_code_max_validity_days"))
	return out


def share_link(code):
	"""A wa.me link carrying the code, the visitor and when it stops working."""
	from urllib.parse import quote

	until = frappe.utils.format_datetime(code.valid_to, "EEE d MMM, h:mm a")
	text = f"{branding.estate_name()} access code {code.code} for {code.visitor}. Valid until {until}."
	if code.code_type == "Special":
		text += f" Up to {code.max_uses} entries."
	return "https://wa.me/?text=" + quote(text)


def household_data(unit):
	from estate_ops.access import household

	if not unit:
		return []
	members = household.active_members(unit)
	for m in members:
		m.phone = household.mask_phone(m.mobile_no or "")
		m.can_be_deputy = m.role in ("Household", "Staff") and bool(m.whatsapp_verified)
	return members


def home_data(customer, unit):
	if not unit:
		return {}
	u = frappe.db.get_value("Unit", unit, ["unit_type", "building", "owner_occupied"], as_dict=True)
	building = frappe.db.get_value("Building", u.building, ["building_name", "building_type"], as_dict=True) if u.building else None
	return {
		"unit_type": u.unit_type,
		"building": building,
		"owner_name": frappe.db.get_value("Customer", owner, "customer_name") if (owner := ownership.effective_owner(unit)[0]) else None,
		"owner_occupied": u.owner_occupied,
	}


def pay_screen(customer):
	"""Everything the amount screen needs (used by /my-estate/pay and a pay link)."""
	from estate_ops.portal import accounts

	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"customer": customer, "docstatus": 1, "outstanding_amount": [">", 0]},
		fields=["name", "posting_date", "due_date", "outstanding_amount", "charge_kind"],
		order_by="due_date asc",
	)
	invoices = [i for i in invoices if i.charge_kind != "Rent"]  # rent has its own payment path (rentals/invoicing.py): it is never in the estate's pay amount
	invoices += [frappe._dict(name=d.name, posting_date=d.posting_date, due_date=d.due_date, outstanding_amount=d.outstanding_amount)
		for d in transfers.open_debts(customer)]
	owed = sum(i.outstanding_amount for i in invoices)
	monthly = credit_mod.monthly_total(customer)
	choices = [{"label": f"{n} month" + ("s" if n > 1 else ""), "amount": round(monthly * n)} for n in (1, 3, 6, 12)] if monthly > 0 else []
	from estate_ops.portal.credit_view import credit_line

	return {
		"invoices": invoices, "owed": owed, "outstanding": owed, "monthly": monthly, "choices": choices,
		"credit_text": credit_line(customer), "payment": accounts.payment_instructions(customer),
	}
