import frappe

from estate_ops.rentals import reports


def execute(filters=None):
	frappe.only_for(reports.ROLES)
	return reports.occupancy_rate(frappe._dict(filters or {}))
