import frappe

from estate_ops.rentals import reports


def execute(filters=None):
	frappe.only_for(reports.ROLES)
	return reports.occupancy_board(frappe._dict(filters or {}))
