"""Phase 4 (generic release): the main staff workspace is "Estate" on every site. A site provisioned before this
has it under the forked estate's name: renamed, so each user's default workspace follows. Idempotent."""

import frappe

OLD, NEW = "Kingsbay Estate", "Estate"


def execute():
	if frappe.db.exists("Workspace", OLD) and not frappe.db.exists("Workspace", NEW):
		frappe.rename_doc("Workspace", OLD, NEW, force=True, show_alert=False)
		frappe.db.set_value("Workspace", NEW, {"label": NEW, "title": NEW})
