"""Refunds owed to former residents: Due, Overdue and Paid."""

import frappe
from frappe import _
from frappe.utils import getdate, today

ROLES = {"Estate Accountant", "Estate Manager", "Estate President", "Estate Auditor", "System Manager"}


def execute(filters=None):
	if not ROLES & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	filters = frappe._dict(filters or {})
	columns = [
		{"label": _("Move-out"), "fieldname": "name", "fieldtype": "Data", "width": 150},
		{"label": _("Former resident"), "fieldname": "person_name", "fieldtype": "Data", "width": 200},
		{"label": _("Unit"), "fieldname": "unit", "fieldtype": "Link", "options": "Unit", "width": 160},
		{"label": _("Amount"), "fieldname": "credit_amount", "fieldtype": "Currency", "width": 120},
		{"label": _("Due date"), "fieldname": "refund_due_date", "fieldtype": "Date", "width": 120},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 100},
		{"label": _("Paid on"), "fieldname": "refund_paid_on", "fieldtype": "Date", "width": 120},
		{"label": _("Payment reference"), "fieldname": "refund_reference", "fieldtype": "Data", "width": 180},
	]
	conditions = {"refund_status": ["in", ["Due", "Paid"]]}
	if filters.get("company"):
		conditions["company"] = filters.company
	rows = frappe.get_all("Move Out Request", filters=conditions, order_by="refund_due_date asc",
		fields=["name", "person_name", "unit", "credit_amount", "refund_due_date", "refund_status", "refund_paid_on", "refund_reference"])
	for row in rows:
		overdue = row.refund_status == "Due" and getdate(row.refund_due_date) < getdate(today())
		row.status = "Overdue" if overdue else row.refund_status
	return columns, rows
