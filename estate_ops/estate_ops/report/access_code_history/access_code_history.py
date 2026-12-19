import frappe
from frappe import _
from frappe.utils import add_days, getdate

from estate_ops.access import history

ALLOWED = {"Estate Administrator", "Estate President", "Estate Office", "Auditor", "System Manager"}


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

	# Same columns, order and wording as the WhatsApp PDF (plus Unit, since this
	# report spans units, and a link to the Access Code itself).
	columns = [
		{"label": _("#"), "fieldname": "idx", "fieldtype": "Int", "width": 45},
		{"label": _("Unit"), "fieldname": "unit", "fieldtype": "Link", "options": "Unit", "width": 110},
		{"label": _("Code"), "fieldname": "masked_code", "fieldtype": "Data", "width": 80},
		{"label": _("Visitor"), "fieldname": "visitor", "fieldtype": "Data", "width": 150},
		{"label": _("Type"), "fieldname": "code_type", "fieldtype": "Data", "width": 75},
		{"label": _("Created by"), "fieldname": "created_by", "fieldtype": "Data", "width": 140},
		{"label": _("Created"), "fieldname": "created_text", "fieldtype": "Data", "width": 120},
		{"label": _("Validity"), "fieldname": "validity", "fieldtype": "Data", "width": 80},
		{"label": _("Valid until"), "fieldname": "valid_until_text", "fieldtype": "Data", "width": 120},
		{"label": _("Uses (used/allowed)"), "fieldname": "uses_text", "fieldtype": "Data", "width": 110},
		{"label": _("Check-ins (time · gate · people · guard)"), "fieldname": "checkins_text", "fieldtype": "Small Text", "width": 300},
		{"label": _("Notice"), "fieldname": "notice_text", "fieldtype": "Small Text", "width": 200},
		{"label": _("Final status"), "fieldname": "status_label", "fieldtype": "Data", "width": 190},
		{"label": _("Access Code"), "fieldname": "name", "fieldtype": "Link", "options": "Access Code", "width": 100},
	]
	data = []
	for i, r in enumerate(rows, 1):
		r["idx"] = i
		r["created_text"] = history.fmt(r["created_at"])
		r["valid_until_text"] = history.fmt(r["valid_until"])
		r["uses_text"] = history.uses_text(r)
		r["checkins_text"] = "\n".join(history.checkin_lines(r))
		r["notice_text"] = "\n".join(history.notice_lines(r))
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
