"""Rejected by Meta and retired: kingsbay_code_checkin, kingsbay_code_used and kingsbay_code_checkin_special
(replaced by kingsbay_visitor_pass_used and kingsbay_visitor_pass_checkin, which carry no access code).
Remove their tracking rows (never an approved one)."""

import frappe


def execute():
	for name in ("kingsbay_code_checkin", "kingsbay_code_used", "kingsbay_code_checkin_special"):
		if frappe.db.exists("WhatsApp Template Status", name) and frappe.db.get_value("WhatsApp Template Status", name, "status") != "APPROVED":
			frappe.delete_doc("WhatsApp Template Status", name, ignore_permissions=True, force=True)
