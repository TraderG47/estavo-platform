"""Phase 1b (spec 10): the old role names are removed and every permission moves to the estate role set.

* Users of an old role get its new one, and every stored Link to Role is renamed: Estate Manager -> Estate Office, Estate Accountant -> Finance Office,
  Estate Auditor -> Auditor.
* Permission rows of the old roles go, and so do stray rows of the staff roles that the release does not ship
  (named by hash, not "<DocType>-<Role>-<level>" like the fixture's): the fixture, synced after this patch, is the
  whole permission set. Rows added in code (the Auditor's read rules, the Master's) are rebuilt after migrate.
* The old Role records go last.
"""

import re

import frappe

RENAMED = {"Estate Manager": "Estate Office", "Estate Accountant": "Finance Office", "Estate Auditor": "Auditor"}
STAFF = ("Estate President", "Estate Administrator", "Estate Office", "Finance Office")


def _role_links():
	"""(doctype, field) of every Link to Role stored in a table of its own (not Has Role, handled above)."""
	rows = frappe.db.sql("""select parent, fieldname from `tabDocField` where fieldtype = 'Link' and options = 'Role'
		union select dt, fieldname from `tabCustom Field` where fieldtype = 'Link' and options = 'Role'""")
	out = []
	for doctype, field in rows:
		if doctype == "Has Role" or frappe.get_meta(doctype).issingle or not frappe.db.has_column(doctype, field):
			continue
		out.append((doctype, field))
	return out


def execute():
	for old, new in RENAMED.items():  # also where the Role record is already gone: its links may remain
		if not frappe.db.exists("Role", new):
			frappe.get_doc({"doctype": "Role", "role_name": new, "desk_access": 1}).insert(ignore_permissions=True)
		users = frappe.db.sql_list("select distinct parent from `tabHas Role` where role = %s and parenttype = 'User'", old)
		for user in users:
			if not frappe.db.exists("Has Role", {"parent": user, "parenttype": "User", "role": new}):
				frappe.get_doc({"doctype": "Has Role", "parent": user, "parenttype": "User", "parentfield": "roles", "role": new}).db_insert()
		frappe.db.delete("Custom DocPerm", {"role": old})
		for doctype, field in _role_links():  # e.g. Estate Settings' exit-form roles, report and workspace roles
			frappe.db.sql(f"update `tab{doctype}` set `{field}` = %s where `{field}` = %s", (new, old))
	fixture_name = re.compile(r"^.+-(%s)-\d+$" % "|".join(re.escape(r) for r in STAFF))
	for row in frappe.get_all("Custom DocPerm", filters={"role": ["in", STAFF]}, fields=["name"]):
		if not fixture_name.match(row.name):
			frappe.db.delete("Custom DocPerm", {"name": row.name})
	for old in RENAMED:
		if frappe.db.exists("Role", old):
			frappe.db.delete("Has Role", {"role": old})
			frappe.delete_doc("Role", old, force=True, ignore_permissions=True)
	frappe.clear_cache()
