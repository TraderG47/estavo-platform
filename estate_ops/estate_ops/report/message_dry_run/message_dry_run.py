"""Message dry run (System Manager, Estate Administrator, Estate President): for each scheduled job that can send a message, who would receive
what if it ran now. It sends nothing and changes nothing (see estate_ops/utils/message_dry_run.py)."""

import frappe
from frappe import _

from estate_ops.utils import message_dry_run

COLUMNS = (
	("job", "Job", "Data", 260), ("status", "Result", "Data", 170), ("channel", "Channel", "Data", 90),
	("message", "Message", "Data", 240), ("recipient", "Recipient", "Data", 200), ("address", "Number / address / reason", "Data", 220),
	("demo", "DEMO", "Check", 70),
)


def execute(filters=None):
	frappe.only_for(("System Manager", "Estate Administrator", "Estate President", "Auditor"))
	filters = frappe._dict(filters or {})
	rows = message_dry_run.run_isolated(include_monthly=bool(int(filters.include_monthly or 0)), demo_only=bool(int(filters.demo_only or 0)))
	columns = [{"fieldname": f, "label": _(label), "fieldtype": t, "width": w} for f, label, t, w in COLUMNS]
	outside = message_dry_run.real_recipients(rows)
	summary = [{"value": len(outside), "label": _("Would reach someone who is not DEMO"), "datatype": "Int", "indicator": "Red" if outside else "Green"}]
	return columns, rows, None, None, summary
