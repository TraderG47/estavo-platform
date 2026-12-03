import frappe


def execute():
	"""Existing Estate Settings rows get the default alert threshold."""
	frappe.reload_doc("estate_ops", "doctype", "estate_settings")
	frappe.db.sql("update `tabEstate Settings` set failed_link_alert_threshold = 10 where ifnull(failed_link_alert_threshold, 0) = 0")
