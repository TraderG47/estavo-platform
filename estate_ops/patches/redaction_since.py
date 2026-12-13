"""The moment redaction starts: log entries written before it are left unchanged (R-07)."""

import frappe


def execute():
	if not frappe.db.get_default("estate_redaction_since"):
		frappe.db.set_default("estate_redaction_since", frappe.utils.now())
