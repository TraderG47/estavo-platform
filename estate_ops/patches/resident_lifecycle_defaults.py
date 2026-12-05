"""One-time: give existing estates the starting Resident lifecycle values, mark the access-code charge Items and
switch landlord clearance off for the Willcrown block. A patch runs once, so a later migrate never overwrites what
has since been set in the GUI."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_field

from estate_ops.utils import lifecycle

NO_CLEARANCE_BLOCKS = ("Willcrown Estate Community",)


def execute():
	for company in frappe.get_all("Estate Settings", pluck="name"):
		frappe.db.set_value("Estate Settings", company, {**lifecycle.SWITCHES, **lifecycle.VALUES}, update_modified=False)
		if not frappe.db.exists("Estate Exit Form Role", {"parenttype": "Estate Settings", "parent": company}):
			for i, role in enumerate(lifecycle.DEFAULT_EXIT_ROLES, 1):
				frappe.get_doc(
					{"doctype": "Estate Exit Form Role", "parenttype": "Estate Settings", "parent": company,
					 "parentfield": lifecycle.ROLE_TABLE, "idx": i, "role": role}
				).db_insert()
	# Fixtures are synced after patches, so create the field here (the fixture then matches it).
	create_custom_field("Item", {"fieldname": "estate_access_code_charge", "fieldtype": "Check", "label": "This is an access-code charge", "insert_after": "vat_pricing"})
	for item in frappe.get_all("Item", filters={"item_code": ["like", "Access Code Service%"]}, pluck="name"):
		frappe.db.set_value("Item", item, "estate_access_code_charge", 1, update_modified=False)
	for block in NO_CLEARANCE_BLOCKS:
		if frappe.db.exists("Block", block):
			frappe.db.set_value("Block", block, "requires_landlord_clearance", 0, update_modified=False)
