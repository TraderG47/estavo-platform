"""The Estate Auditor role must exist before the DocType JSON files that name it are synced."""

import frappe


def execute():
	if not frappe.db.exists("Role", "Estate Auditor"):
		frappe.get_doc({"doctype": "Role", "role_name": "Estate Auditor", "desk_access": 1, "two_factor_auth": 1}).insert(ignore_permissions=True)
