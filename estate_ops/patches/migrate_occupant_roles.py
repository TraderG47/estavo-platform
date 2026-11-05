"""Occupancy model: occupant roles become Primary Resident / Household / Staff
("Owner" and "Tenant" are gone). Runs BEFORE the model sync, on the raw column.

* a row that was the primary occupant (is_primary = 1) -> Primary Resident
* any other Owner / Tenant row -> Household
"""

import frappe


def execute():
	if not frappe.db.has_column("Unit Occupant", "role"):
		return
	frappe.db.sql(
		"update `tabUnit Occupant` set role = 'Primary Resident', is_primary = 1 where role in ('Owner', 'Tenant') and is_primary = 1"
	)
	frappe.db.sql("update `tabUnit Occupant` set role = 'Household', is_primary = 0 where role in ('Owner', 'Tenant')")
	# Defensive: is_primary now follows the role.
	frappe.db.sql("update `tabUnit Occupant` set is_primary = (role = 'Primary Resident')")
