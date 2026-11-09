"""Fines became free-form: Approved -> Declared, Rejected -> Withdrawn, renamed approval fields,
and every existing fine gets a date and time (when it was proposed)."""

import frappe
from frappe.model.utils.rename_field import rename_field


def execute():
	if not frappe.db.table_exists("Infraction"):
		return
	for old, new in (("approved_by", "declared_by"), ("approved_on", "declared_on"), ("rejection_reason", "withdrawal_reason")):
		if frappe.db.has_column("Infraction", old):
			rename_field("Infraction", old, new)
	frappe.db.sql("update `tabInfraction` set status = 'Declared' where status = 'Approved'")
	frappe.db.sql("update `tabInfraction` set status = 'Withdrawn' where status = 'Rejected'")
	frappe.db.sql("update `tabInfraction` set incident_on = creation where incident_on is null")
