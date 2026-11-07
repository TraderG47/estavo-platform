import frappe
from frappe import _

ALLOWED = {"Estate Manager"}


def execute(filters=None):
	"""Estate Manager only (spec §2): current LAWMA defaulters with the date each unit became one,
	reminders sent and the date paid."""
	if not ALLOWED & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	filters = frappe._dict(filters or {})
	conditions = {}
	if filters.get("only_unpaid"):
		conditions["paid_on"] = ["is", "not set"]
	columns = [
		{"label": _("Unit"), "fieldname": "address", "fieldtype": "Data", "width": 170},
		{"label": _("Billed party"), "fieldname": "customer", "fieldtype": "Link", "options": "Customer", "width": 170},
		{"label": _("Month"), "fieldname": "month", "fieldtype": "Data", "width": 120},
		{"label": _("Amount owed"), "fieldname": "amount", "fieldtype": "Currency", "width": 120},
		{"label": _("Became defaulter on"), "fieldname": "listed_on", "fieldtype": "Date", "width": 140},
		{"label": _("Reminders sent"), "fieldname": "reminders_sent", "fieldtype": "Int", "width": 110},
		{"label": _("Paid on"), "fieldname": "paid_on", "fieldtype": "Date", "width": 110},
	]
	data = frappe.get_all(
		"LAWMA Defaulter", filters=conditions, order_by="listed_on desc, address", limit_page_length=0,
		fields=["address", "customer", "month", "amount", "listed_on", "reminders_sent", "paid_on"],
	)
	return columns, data
