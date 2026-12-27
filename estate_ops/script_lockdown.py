"""Nobody on an estate can put code on a page (console v2, defence in depth). Frappe lets every Desk User create a Custom HTML Block, whose HTML and JavaScript
run in the browser of anyone who opens the workspace it sits on: an Estate Office clerk could run script in the President's session. Server scripts are
off (server_script_enabled is never set) and the Server Script, System Console and Client Script doctypes are for platform roles only; this closes the one
doctype where Frappe's own default let every staff user write code. Run after each migrate; it only removes rights."""
import frappe

CODE_DOCTYPES_FOR_PLATFORM_ONLY = ("Custom HTML Block",)


def apply():
	for doctype in CODE_DOCTYPES_FOR_PLATFORM_ONLY:
		if not frappe.db.exists("DocType", doctype):
			continue
		frappe.permissions.setup_custom_perms(doctype)  # a Custom DocPerm set replaces the DocType's own, so the defaults are copied first
		changed = False
		for name in frappe.get_all("Custom DocPerm", filters={"parent": doctype, "role": "Desk User"}, or_filters={"create": 1, "write": 1, "delete": 1}, pluck="name"):
			frappe.delete_doc("Custom DocPerm", name, ignore_permissions=True, force=True)
			changed = True
		if changed:
			frappe.clear_cache(doctype=doctype)
