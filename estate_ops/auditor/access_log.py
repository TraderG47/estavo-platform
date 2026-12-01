"""The Access Log for an Estate Auditor's reads and exports.

Frappe already writes an Access Log row for print views, PDF and list exports. The auditor's other reads (opening a
document, a list, a report, a report export) are not logged by Frappe, so a request hook records them: one row per
request, who, what and the filters. Nothing else is slowed: other users return after one role lookup (cached)."""

import frappe

READ = {
	"frappe.desk.form.load.getdoc": ("doctype", "name"),
	"frappe.desk.reportview.get": ("doctype", None),
	"frappe.desk.reportview.get_list": ("doctype", None),
	"frappe.client.get": ("doctype", "name"),
	"frappe.client.get_list": ("doctype", None),
	"frappe.desk.query_report.run": (None, None),
}
EXPORT = {"frappe.desk.query_report.export_query": "Export"}


def before_request():
	user = frappe.session.user
	if user in ("Guest", "Administrator") or not frappe.local.form_dict:
		return
	cmd = frappe.local.form_dict.get("cmd")
	if cmd not in READ and cmd not in EXPORT:
		return
	from estate_ops.auditor.setup import ROLE

	if ROLE not in frappe.get_roles(user):
		return
	record(cmd, frappe.local.form_dict)


def record(cmd: str, form: dict):
	from frappe.core.doctype.access_log.access_log import make_access_log

	method = EXPORT.get(cmd, "Read")
	doctype_key, name_key = READ.get(cmd, (None, None))
	report = form.get("report_name") if cmd == "frappe.desk.query_report.run" or cmd in EXPORT else None
	make_access_log(
		doctype=form.get(doctype_key) if doctype_key else None,
		document=form.get(name_key) if name_key else None,
		method=method,
		report_name=report,
		filters=form.get("filters"),
	)
