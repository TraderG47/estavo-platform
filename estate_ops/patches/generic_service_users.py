"""Phase 4 (generic release): the platform's service users move from the forked estate's domain to estavo.invalid.
Renamed, not recreated, so every record that names them (owner, modified_by, comments) follows. Idempotent."""

import frappe

RENAMES = {
	"payment.gateway@kingsbayestate.com.ng": "payment.gateway@estavo.invalid",
	"whatsapp.service@kingsbayestate.com.ng": "whatsapp.service@estavo.invalid",
	"resident.link@kingsbayestate.com.ng": "resident.link@estavo.invalid",
}


def execute():
	for old, new in RENAMES.items():
		if frappe.db.exists("User", old) and not frappe.db.exists("User", new):
			frappe.rename_doc("User", old, new, force=True, show_alert=False)
			frappe.db.set_value("User", new, "email", new)
