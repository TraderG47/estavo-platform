"""The Estate Accountant workspace now has its own cards; drop the three generic ones."""

import frappe


def execute():
	for name in ("Draft payments", "Unpaid invoices", "Overdue invoices"):
		if frappe.db.exists("Number Card", name):
			frappe.delete_doc("Number Card", name, ignore_permissions=True, force=True)
