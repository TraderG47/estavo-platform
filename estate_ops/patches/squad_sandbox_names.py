"""Estate-side names no longer mention the merchant (Flexsource) that currently owns the sandbox account:

* gateway ID  flexsource-sandbox  ->  squad-sandbox, label "Squad - Sandbox"
* its clearing ledger  "Squad Clearing (Flexsource - Squad sandbox)"  ->  "Squad Clearing (Sandbox)"
  (the future live account is squad-live / "Squad - Live" / "Squad Clearing")
* the merchant moves to a desk-only note field (merchant_note)
* every gateway record shows the one permanent webhook URL (no ?account=)

Uses Frappe's rename_doc (the encrypted key and every link follow) and ERPNext's own account rename.
Safe to re-run."""

import frappe

DT = "Estate Payment Gateway"
RENAMES = {
	"flexsource-sandbox": {
		"new_id": "squad-sandbox", "label": "Squad - Sandbox", "note": "Flexsource's Squad sandbox account",
		"clearing": ("Squad Clearing (Flexsource - Squad sandbox)", "Squad Clearing (Sandbox)"),
	}
}


def execute():
	from erpnext.accounts.doctype.account.account import update_account_number

	frappe.set_user("Administrator")
	for old_id, plan in RENAMES.items():
		current_id = old_id if frappe.db.exists(DT, old_id) else plan["new_id"]
		if not frappe.db.exists(DT, current_id):
			continue
		# 1. the clearing ledger first (ERPNext's own rename: GL, Modes of Payment and the gateway's link follow);
		#    renaming the gateway first could re-save it and create a second, empty ledger.
		old_clearing, new_clearing = plan["clearing"]
		for row in frappe.get_all("Estate Payment Gateway Company", filters={"parent": current_id}, fields=["company"]):
			abbr = frappe.db.get_value("Company", row.company, "abbr")
			current = f"{old_clearing} - {abbr}"
			if frappe.db.exists("Account", current) and not frappe.db.exists("Account", f"{new_clearing} - {abbr}"):
				update_account_number(current, new_clearing)
		# 2. the gateway: new ID (the key and every link follow), label, and the merchant as a desk note
		if current_id == old_id and not frappe.db.exists(DT, plan["new_id"]):
			frappe.rename_doc(DT, old_id, plan["new_id"], force=True)
		gateway = plan["new_id"] if frappe.db.exists(DT, plan["new_id"]) else current_id
		frappe.db.set_value(DT, gateway, "account_name", plan["label"], update_modified=False)
		if not frappe.db.get_value(DT, gateway, "merchant_note"):
			frappe.db.set_value(DT, gateway, "merchant_note", plan["note"], update_modified=False)
	# any other record that still carries the old free-text merchant, and the one permanent URL on every record
	from estate_ops.estate_ops.doctype.estate_payment_gateway.estate_payment_gateway import webhook_url

	has_old = frappe.db.has_column(DT, "merchant_owner")
	for name in frappe.get_all(DT, pluck="name"):
		if has_old and not frappe.db.get_value(DT, name, "merchant_note"):
			old = frappe.db.get_value(DT, name, "merchant_owner")
			if old:
				frappe.db.set_value(DT, name, "merchant_note", old, update_modified=False)
		frappe.db.set_value(DT, name, "webhook_url", webhook_url(), update_modified=False)
	frappe.db.commit()
