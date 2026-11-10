"""kingsbay_verification_prompt was reclassified as MARKETING by Meta and is replaced by
kingsbay_number_confirmation. Drop its local status row and its Estate Settings entry (the new
template's name is filled in when Meta approves it). The template itself is deleted in WhatsApp
Manager / through the Graph API as a separate, deliberate step."""

import frappe

OLD = "kingsbay_verification_prompt"


def execute():
	if frappe.db.exists("WhatsApp Template Status", OLD):
		frappe.delete_doc("WhatsApp Template Status", OLD, force=True, ignore_permissions=True)
	for company in frappe.get_all("Estate Settings", filters={"wa_template_verification_prompt": OLD}, pluck="name"):
		frappe.db.set_value("Estate Settings", company, "wa_template_verification_prompt", None)
