"""Seed the two usual physical gates (Main Gate, Back Gate) and set each estate's default gate to Main Gate."""

import frappe

GATES = ("Main Gate", "Back Gate")


def ensure_gates(company: str):
	for name in GATES:
		if not frappe.db.exists("Gate", name):
			frappe.get_doc({"doctype": "Gate", "gate_name": name, "company": company, "gate_type": "Physical", "active": 1}).insert(ignore_permissions=True)


def execute():
	frappe.reload_doc("estate_ops", "doctype", "gate")
	frappe.reload_doc("estate_ops", "doctype", "estate_settings")
	for company in frappe.get_all("Estate Settings", pluck="name"):
		ensure_gates(company)
		if not frappe.db.get_value("Estate Settings", company, "default_gate"):
			frappe.db.set_value("Estate Settings", company, "default_gate", "Main Gate")
