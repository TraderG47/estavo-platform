"""When our gateway doctype was still called "Payment Gateway Account" it shared ERPNext's table. It is
now "Estate Payment Gateway" (ERPNext's own doctype is restored and untouched), so remove what is left
of ours: the extra columns on ERPNext's `tabPayment Gateway Account` (Frappe's own trim_tables, which only
drops columns the DocType does not define) and the orphan child table of our old doctype. Only ever
acts on empty tables. Safe to re-run."""

import frappe
from frappe.model.meta import trim_tables

ERPNEXT_DT = "Payment Gateway Account"
OLD_CHILD = "Payment Gateway Account Company"


def execute():
	if frappe.db.exists("DocType", ERPNEXT_DT) and frappe.db.get_value("DocType", ERPNEXT_DT, "module") == "Accounts" \
		and frappe.db.table_exists(ERPNEXT_DT) and frappe.db.count(ERPNEXT_DT) == 0:
		trim_tables(doctype=ERPNEXT_DT, quiet=True)
	if not frappe.db.exists("DocType", OLD_CHILD) and frappe.db.table_exists(OLD_CHILD) and frappe.db.count(OLD_CHILD) == 0:
		frappe.db.sql_ddl(f"DROP TABLE `tab{OLD_CHILD}`")
