"""The permission fixtures carry production's Custom DocPerm rows by name. A site that already had its own row for the
same doctype, role and level (made by an earlier migrate or by hand) would then hold two. The fixture's row wins."""

import json

import frappe


def remove_duplicate_rows():
	with open(frappe.get_app_path("estate_ops", "fixtures", "custom_docperm.json")) as f:
		rows = json.load(f)
	names = {r["name"] for r in rows}
	keys = {(r["parent"], r["role"], int(r.get("permlevel") or 0), int(r.get("if_owner") or 0)) for r in rows}
	parents = sorted({r["parent"] for r in rows})
	touched = set()
	for row in frappe.get_all("Custom DocPerm", filters={"parent": ["in", parents]}, fields=["name", "parent", "role", "permlevel", "if_owner"]):
		if row.name not in names and (row.parent, row.role, row.permlevel or 0, row.if_owner or 0) in keys:
			frappe.db.delete("Custom DocPerm", {"name": row.name})
			touched.add(row.parent)
	for parent in touched:
		frappe.clear_cache(doctype=parent)
	remove_duplicate_report_roles()


def remove_duplicate_report_roles():
	"""One Custom Role per report or page (Frappe reads only one): the fixture's row wins."""
	with open(frappe.get_app_path("estate_ops", "fixtures", "custom_role.json")) as f:
		rows = json.load(f)
	for row in rows:
		for field in ("report", "page"):
			if row.get(field):
				for name in frappe.get_all("Custom Role", filters={field: row[field], "name": ["!=", row["name"]]}, pluck="name"):
					frappe.delete_doc("Custom Role", name, ignore_permissions=True, force=True)
