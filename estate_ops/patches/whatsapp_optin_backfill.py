"""Fill the opt-in record from what is on record: a number has messaged if the Message Log holds a
message from it, and is opted in if a YES from the current number is there and the person is a
verified occupant. Nobody else is opted in."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from estate_ops.whatsapp.contacts import normalize_phone


def execute():
	# fixtures (which also define these) are applied after patches
	create_custom_fields({"Contact": [
		{"fieldname": "whatsapp_messaged_number", "label": "WhatsApp Number That Messaged", "fieldtype": "Data", "read_only": 1, "no_copy": 1},
		{"fieldname": "whatsapp_messaged_on", "label": "First Messaged On", "fieldtype": "Datetime", "read_only": 1, "no_copy": 1},
		{"fieldname": "whatsapp_optin_number", "label": "WhatsApp Number Opted In", "fieldtype": "Data", "read_only": 1, "no_copy": 1},
		{"fieldname": "whatsapp_opted_in_on", "label": "Opted In On", "fieldtype": "Datetime", "read_only": 1, "no_copy": 1},
	]})
	backfill()


def backfill():
	first, yes = {}, {}
	for number, body, created in frappe.db.sql("select phone_number, message_body, creation from `tabWhatsApp Message Log` order by creation"):
		key = normalize_phone(number or "")
		if len(key) < 10:
			continue
		first.setdefault(key, created)
		if (body or "").strip().upper() == "YES":
			yes[key] = created
	verified = set(frappe.db.sql_list("select contact from `tabUnit Occupant` where parenttype = 'Unit' and whatsapp_verified = 1 and active_to is null"))
	for name, mobile in frappe.db.sql("select name, mobile_no from `tabContact` where ifnull(mobile_no, '') != ''"):
		key = normalize_phone(mobile)
		if key not in first:
			continue
		values = {"whatsapp_messaged_number": key, "whatsapp_messaged_on": first[key]}
		if key in yes and name in verified:
			values.update(whatsapp_optin_number=key, whatsapp_opted_in_on=yes[key])
		frappe.db.set_value("Contact", name, values, update_modified=False)
