"""Number-card methods for the Kingsbay Estate workspace (counts of units by account status)."""

import frappe

from estate_ops.utils.account_status import get_customer_account_status


def _count(status):
	n = 0
	for unit in frappe.get_all("Unit", filters={"status": "Occupied", "occupant": ["is", "set"]}, fields=["name", "occupant"]):
		if get_customer_account_status(unit.occupant, unit.name)["status"] == status:
			n += 1
	return n


@frappe.whitelist()
def units_in_grace():
	return {"value": _count("Grace"), "fieldtype": "Int", "route": ["List", "Unit"]}


@frappe.whitelist()
def units_suspended():
	return {"value": _count("Suspended"), "fieldtype": "Int", "route": ["List", "Unit Suspension"]}
