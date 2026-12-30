import frappe

from estate_ops.rentals import reports


def execute(filters=None):
	frappe.only_for(reports.ROLES)
	return reports.vacancy_report(frappe._dict(filters or {}))
