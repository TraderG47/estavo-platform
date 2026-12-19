import frappe
from frappe import _

ALLOWED = {"Estate Administrator", "Estate President", "Finance Office", "Auditor", "System Manager"}


def execute(filters=None):
	"""Estate Administrator only (spec §2): current LAWMA defaulters with the date each unit became one,
	reminders sent and the date paid."""
	if not ALLOWED & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	filters = frappe._dict(filters or {})
	from estate_ops.estate_ops.doctype.estate_settings.estate_settings import lawma_enabled

	companies = frappe.get_all("Company", pluck="name")
	switched_off = bool(companies) and not any(lawma_enabled(c) for c in companies)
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
	if switched_off:
		return columns, [], _("LAWMA is switched off. Turn it back on in Estate Settings (System Manager) to use this report.")
	data = frappe.get_all(
		"LAWMA Defaulter", filters=conditions, order_by="listed_on desc, address", limit_page_length=0,
		fields=["address", "customer", "month", "amount", "listed_on", "reminders_sent", "paid_on"],
	)
	return columns, data
