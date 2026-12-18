"""Spec §1/§8 (Phase 4): the three standard building types and matching unit types,
a unit label for Terrace/Flats, and a per-Unit owner contact."""

import frappe

BUILDING_TYPES = {"Detached House": "Standalone", "Block of Flats": "Flats", "Terrace": "Terrace", "Other": "Standalone"}
UNIT_TYPES = {"Bungalow": "Standalone", "Duplicate": "Standalone", "Terrace": "Terrace unit", "Flat": "Flat", "Other": "Standalone"}


def execute():
	for old, new in BUILDING_TYPES.items():
		frappe.db.sql("update `tabBuilding` set building_type = %s where building_type = %s", (new, old))
	for old, new in UNIT_TYPES.items():
		frappe.db.sql("update `tabUnit` set unit_type = %s where unit_type = %s", (new, old))
	# "House 17, Unit 2" -> label "Unit 2"
	for unit in frappe.get_all("Unit", filters={"unit_label": ["is", "not set"]}, fields=["name"]):
		if ", " in unit.name:
			frappe.db.set_value("Unit", unit.name, "unit_label", unit.name.split(", ", 1)[1], update_modified=False)
	# owner contact: default from the Building when the owner is the Building's owner
	for unit in frappe.get_all("Unit", filters={"owner_contact": ["is", "not set"], "owner_customer": ["is", "set"]}, fields=["name", "owner_customer", "building"]):
		building = frappe.db.get_value("Building", unit.building, ["owner_customer", "owner_contact"], as_dict=True)
		if building and building.owner_customer == unit.owner_customer and building.owner_contact:
			frappe.db.set_value("Unit", unit.name, "owner_contact", building.owner_contact, update_modified=False)
