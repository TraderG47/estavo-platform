import frappe
from frappe import _

ALLOWED = {"Estate Administrator", "Estate President", "Finance Office", "Auditor", "System Manager"}


def execute(filters=None):
	if not ALLOWED & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	filters = frappe._dict(filters or {})
	conditions = {}
	for key in ("acted_by", "customer", "outcome"):
		if filters.get(key):
			conditions[key] = filters[key]
	if filters.from_date:
		conditions["creation"] = [">=", filters.from_date]
	columns = [
		{"label": _("When"), "fieldname": "creation", "fieldtype": "Datetime", "width": 160},
		{"label": _("Acted By"), "fieldname": "acted_by", "fieldtype": "Link", "options": "User", "width": 180},
		{"label": _("Outcome"), "fieldname": "outcome", "fieldtype": "Data", "width": 170},
		{"label": _("Action"), "fieldname": "action", "fieldtype": "Data", "width": 220},
		{"label": _("Customer"), "fieldname": "customer", "fieldtype": "Link", "options": "Customer", "width": 160},
		{"label": _("Related Staff"), "fieldname": "related_staff", "fieldtype": "Data", "width": 180},
		{"label": _("Document"), "fieldname": "reference_name", "fieldtype": "Data", "width": 180},
		{"label": _("Detail"), "fieldname": "detail", "fieldtype": "Data", "width": 260},
	]
	data = frappe.get_all(
		"Staff Action Log", filters=conditions, order_by="creation desc", limit_page_length=0,
		fields=["creation", "acted_by", "outcome", "action", "customer", "related_staff", "reference_name", "detail"],
	)
	return columns, data
