import frappe

from estate_ops.rentals import reports


def execute(filters=None):
	frappe.only_for(reports.ROLES)
	return reports.rent_roll(frappe._dict(filters or {}))
