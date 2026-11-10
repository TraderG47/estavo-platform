"""Our gateway account doctype was first named "Payment Gateway Account", which is also the name of an
ERPNext doctype (used by its Payment Request and Subscription Plan). Ours took over the DocType row.
It is now "Estate Payment Gateway", with a short ID (the slug used in the webhook URL) and a label.

This copies every old row (and its encrypted key, which is never printed) across, re-points every link,
removes the old rows, and gives ERPNext its own doctype back. Safe to re-run."""

import re

import frappe
from frappe.utils.password import delete_all_passwords_for, get_decrypted_password

OLD, NEW = "Payment Gateway Account", "Estate Payment Gateway"
OLD_CHILD = "Payment Gateway Account Company"
KNOWN_IDS = {"Flexsource - Squad sandbox": "flexsource-sandbox"}
LINKS = (("Estate Settings", "active_gateway_account"), ("Gateway Transaction", "gateway_account"), ("Gateway Event", "gateway_account"),
	("Gateway Change Log", "gateway_account"), ("Payment Entry", "gateway_account"))


def slug(label: str) -> str:
	return KNOWN_IDS.get(label) or (re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "gateway")


def execute():
	if frappe.db.table_exists(OLD) and "mock_mode" in frappe.db.get_table_columns(OLD):
		for row in frappe.db.sql(f"select * from `tab{OLD}` where ifnull(account_name, '') != ''", as_dict=True):
			copy_one(row)
	if frappe.db.exists("DocType", OLD) and frappe.db.get_value("DocType", OLD, "module") != "Accounts":
		frappe.reload_doc("accounts", "doctype", "payment_gateway_account", force=True)  # ERPNext's own definition back
	if frappe.db.exists("DocType", OLD_CHILD) and frappe.db.get_value("DocType", OLD_CHILD, "module") == "Estate Ops":
		frappe.delete_doc("DocType", OLD_CHILD, force=True, ignore_permissions=True)
	frappe.db.commit()


def copy_one(row):
	old_id, label = row["name"], row["account_name"]
	new_id = slug(label)
	if not frappe.db.exists(NEW, new_id):
		key = get_decrypted_password(OLD, old_id, "secret_key", raise_exception=False)
		companies = frappe.db.sql(f"select company from `tab{OLD_CHILD}` where parent = %s order by idx", old_id) if frappe.db.table_exists(OLD_CHILD) else []
		doc = frappe.get_doc(
			{
				"doctype": NEW, "gateway_id": new_id, "account_name": label, "provider": row.get("provider") or "Squad", "merchant_owner": row.get("merchant_owner"),
				"environment": row.get("environment") or "sandbox", "enabled": row.get("enabled"), "mock_mode": row.get("mock_mode"),
				"settlement_account": row.get("settlement_account"), "companies": [{"company": c[0]} for c in companies],
			}
		)
		if key:
			doc.secret_key = key
		doc.flags.skip_change_log = True  # a move, not a change
		doc.flags.ignore_permissions = True
		doc.insert()
		if key:
			doc.db_set({"key_changed_on": row.get("key_changed_on"), "key_changed_by": row.get("key_changed_by"), "key_status": row.get("key_status") or doc.key_status})
		del key
	for dt, field in LINKS:
		if frappe.db.table_exists(dt) and frappe.db.has_column(dt, field):
			for name in frappe.get_all(dt, filters={field: old_id}, pluck="name"):
				frappe.db.set_value(dt, name, field, new_id, update_modified=False)
	if frappe.db.table_exists(OLD_CHILD):
		frappe.db.delete(OLD_CHILD, {"parent": old_id})
	delete_all_passwords_for(OLD, old_id)
	frappe.db.delete(OLD, {"name": old_id})
