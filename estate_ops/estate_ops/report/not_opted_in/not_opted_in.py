"""Occupants and owners the estate cannot message on WhatsApp yet: never messaged, or messaged but
not confirmed. The office chases them before go-live."""

import frappe
from frappe import _
from frappe.utils import today

from estate_ops.utils.address import unit_address
from estate_ops.whatsapp import notify, optin
from estate_ops.whatsapp.contacts import normalize_phone, owner_record


def execute(filters=None):
	columns = [
		{"fieldname": "name_on_record", "label": _("Name"), "fieldtype": "Data", "width": 200},
		{"fieldname": "unit", "label": _("Unit"), "fieldtype": "Data", "width": 220},
		{"fieldname": "role", "label": _("Role"), "fieldtype": "Data", "width": 140},
		{"fieldname": "status", "label": _("Status"), "fieldtype": "Data", "width": 200},
		{"fieldname": "email", "label": _("Email on record"), "fieldtype": "Data", "width": 120},
		{"fieldname": "contact", "label": _("Contact"), "fieldtype": "Link", "options": "Contact", "width": 180},
	]
	return columns, rows((filters or {}).get("company"))


def rows(company=None) -> list:
	values = {"t": today(), "company": company}
	people = frappe.db.sql(
		f"""select uo.contact, uo.parent as unit, uo.role from `tabUnit Occupant` uo join `tabUnit` u on u.name = uo.parent
		where uo.parenttype = 'Unit' and (uo.active_from is null or uo.active_from <= %(t)s)
			and (uo.active_to is null or uo.active_to >= %(t)s) {"and u.company = %(company)s" if company else ""}""",
		values, as_dict=True,
	)
	living = set(frappe.db.sql_list(
		"""select contact from `tabUnit Occupant` where parenttype = 'Unit' and (active_from is null or active_from <= %(t)s)
		and (active_to is null or active_to >= %(t)s)""", values))
	owners = set(frappe.db.sql_list(
		f"""select u.owner_contact from `tabUnit` u where ifnull(u.owner_contact, '') != '' {"and u.company = %(company)s" if company else ""}
		union select b.owner_contact from `tabBuilding` b where ifnull(b.owner_contact, '') != '' {"and b.company = %(company)s" if company else ""}""", values))
	for contact in sorted(owners - living):
		record = owner_record(contact)
		if record:
			people.append(frappe._dict(contact=contact, unit=", ".join(record.units), role="Owner"))
	if not people:
		return []
	contacts = {c.name: c for c in frappe.db.sql(
		"""select name, full_name, email_id, mobile_no, estate_resident_status, whatsapp_optin_number, whatsapp_messaged_number,
		verification_denied_on, verification_denied_number from `tabContact` where name in %(names)s""",
		{"names": tuple({p.contact for p in people})}, as_dict=True,
	)}
	addresses = {}

	def address(unit):
		if unit not in addresses:
			addresses[unit] = unit_address(unit)
		return addresses[unit]

	out = []
	for p in people:
		info = contacts.get(p.contact)
		if not info or info.estate_resident_status == "Former Resident" or optin.opted_in_values(info):
			continue
		number = normalize_phone(info.mobile_no or "")
		out.append({
			"name_on_record": info.full_name,
			"unit": ", ".join(address(u) for u in p.unit.split(", ")),
			"role": p.role,
			"status": "Messaged, not confirmed" if number and info.whatsapp_messaged_number == number else "Never messaged",
			"email": "Yes" if notify._real_email(info.email_id) else "No",
			"contact": p.contact,
		})
	return sorted(out, key=lambda r: (r["unit"] or "", r["role"] or "", r["name_on_record"] or ""))
