"""Current and past access holds, by Block, with the months the access-code charge was not billed."""

import frappe
from frappe import _


def execute(filters=None):
	filters = frappe._dict(filters or {})
	conditions = {key: filters[key] for key in ("company", "block", "status") if filters.get(key)}
	columns = [
		{"label": _("Block"), "fieldname": "block", "fieldtype": "Link", "options": "Block", "width": 180},
		{"label": _("Unit"), "fieldname": "unit", "fieldtype": "Link", "options": "Unit", "width": 160},
		{"label": _("Hold"), "fieldname": "name", "fieldtype": "Link", "options": "Access Hold", "width": 140},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 190},
		{"label": _("Reason"), "fieldname": "hold_reason", "fieldtype": "Data", "width": 140},
		{"label": _("Requested by"), "fieldname": "requested_by", "fieldtype": "Data", "width": 200},
		{"label": _("Placed on"), "fieldname": "placed_on", "fieldtype": "Datetime", "width": 160},
		{"label": _("Lifted on"), "fieldname": "lifted_on", "fieldtype": "Datetime", "width": 160},
		{"label": _("Restored on"), "fieldname": "restored_on", "fieldtype": "Datetime", "width": 160},
		{"label": _("Months not billed"), "fieldname": "months_not_billed", "fieldtype": "Data", "width": 220},
	]
	data = frappe.get_list("Access Hold", filters=conditions, order_by="block asc, placed_on desc", limit_page_length=0,
		fields=[c["fieldname"] for c in columns])
	return columns, data
