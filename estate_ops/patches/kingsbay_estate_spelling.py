"""The estate's name is "Kingsbay Estate" (not "KingsBay Estate") in every reply, email,
portal page, PDF and template. The Company name drives all of those, so rename it
(Frappe updates every link), along with the Estate Settings record named after it and the
root Cost Center, and fix the two places that store the name as plain text."""

import frappe

OLD = "KingsBay Estate"
NEW = "Kingsbay Estate"


def _exact(doctype, name):
	return bool(frappe.db.sql(f"select name from `tab{doctype}` where name = binary %s", name))


def execute():
	for doctype, old, new in (
		("Company", OLD, NEW),
		("Estate Settings", OLD, NEW),
		("Cost Center", f"{OLD} - KE", f"{NEW} - KE"),
	):
		if _exact(doctype, old):
			frappe.rename_doc(doctype, old, new, force=True)
	if _exact("Company", NEW):
		frappe.db.set_value("Company", NEW, "company_name", NEW, update_modified=False)
	for table, column in (("tabDefaultValue", "defvalue"), ("tabSingles", "value")):
		frappe.db.sql(f"update `{table}` set `{column}` = %s where `{column}` = binary %s", (NEW, OLD))
	frappe.clear_cache()
