"""The monthly dues charge is called "Monthly estate dues" (it was "Estate Dues"): Frappe's own rename, so every
link follows. Amounts are untouched."""

import frappe


def execute():
	if not frappe.db.table_exists("Item"):
		return
	from estate_ops.billing.setup import rename_dues_item

	rename_dues_item()
