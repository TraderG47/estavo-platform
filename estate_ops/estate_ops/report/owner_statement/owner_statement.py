import frappe
from frappe import _

from estate_ops.rentals import reports, statements


def execute(filters=None):
	frappe.only_for(reports.ROLES)
	f = frappe._dict(filters or {})
	data = statements.statement(f.owner, f.start, f.end)
	columns = [{"fieldname": "building_name", "label": _("Building"), "fieldtype": "Data", "width": 200}] + [
		{"fieldname": k, "label": _(label), "fieldtype": "Currency", "width": 150} for k, label in (
			("invoiced", "Rent invoiced (your share)"), ("received_online", "Paid online to your account"), ("received_offline", "Collected by the estate"),
			("handed_over", "Handed over to you"), ("held", "Still held for you"), ("deposits", "Deposits recorded"))]
	return columns, data["buildings"]
