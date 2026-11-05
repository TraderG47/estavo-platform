import frappe
from frappe import _
from frappe.utils import add_days, getdate

from estate_ops.access import history

ALLOWED = {"Estate Manager", "Estate Office", "System Manager"}


def execute(filters=None):
	if not ALLOWED & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	filters = frappe._dict(filters or {})

	rows = history.collect(
		unit=filters.unit,
		from_datetime=filters.from_date and getdate(filters.from_date),
		to_datetime=filters.to_date and add_days(getdate(filters.to_date), 1),
		code_type=filters.code_type or None,
		final=filters.status or None,
		respect_permissions=True,  # Company User Permission still scopes staff to their estate
	)

	columns = [
		{"label": _("Code"), "fieldname": "masked_code", "fieldtype": "Data", "width": 90},
		{"label": _("Access Code"), "fieldname": "name", "fieldtype": "Link", "options": "Access Code", "width": 100},
		{"label": _("Unit"), "fieldname": "unit", "fieldtype": "Link", "options": "Unit", "width": 110},
		{"label": _("Visitor"), "fieldname": "visitor", "fieldtype": "Data", "width": 150},
		{"label": _("Type"), "fieldname": "code_type", "fieldtype": "Data", "width": 80},
		{"label": _("Created by"), "fieldname": "created_by", "fieldtype": "Data", "width": 150},
		{"label": _("Created at"), "fieldname": "created_at", "fieldtype": "Datetime", "width": 150},
		{"label": _("Validity chosen"), "fieldname": "validity", "fieldtype": "Data", "width": 100},
		{"label": _("Valid until"), "fieldname": "valid_until", "fieldtype": "Datetime", "width": 150},
		{"label": _("Final status"), "fieldname": "status_label", "fieldtype": "Data", "width": 180},
		{"label": _("Max uses"), "fieldname": "max_uses", "fieldtype": "Int", "width": 80},
		{"label": _("Uses consumed"), "fieldname": "uses_count", "fieldtype": "Int", "width": 100},
		{"label": _("Check-ins (time | gate | guard | headcount)"), "fieldname": "checkins_text", "fieldtype": "Small Text", "width": 420},
	]
	data = []
	for r in rows:
		r["checkins_text"] = "; ".join(
			f"{history.fmt(u['used_on'])} | {u['gate']} | {u['guard']} | {u['headcount']}" for u in r["checkins"]
		)
		data.append(r)

	summary = history.summarise(rows)
	report_summary = [
		{"label": _("Codes"), "value": summary["total"], "indicator": "Blue"},
		{"label": _("Standard"), "value": summary["by_type"]["Standard"], "indicator": "Grey"},
		{"label": _("Special"), "value": summary["by_type"]["Special"], "indicator": "Grey"},
		{"label": _("Used"), "value": summary["by_status"]["Used"], "indicator": "Green"},
		{"label": _("Expired"), "value": summary["by_status"]["Expired"], "indicator": "Orange"},
		{"label": _("Cancelled"), "value": summary["by_status"]["Cancelled"], "indicator": "Red"},
		{"label": _("Still active"), "value": summary["by_status"]["Still active"], "indicator": "Blue"},
	]
	return columns, data, None, None, report_summary
