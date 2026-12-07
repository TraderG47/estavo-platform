"""One address string for a unit, used in WhatsApp replies, invoices, statements,
the gate page and reports (spec §1): "House 5" for a Standalone building,
"House 17, Unit 2" for a Terrace, "House 18, Flat 2" for Flats; "Willcrown Banana (Block 3), Flat 4" for a Willcrown flat."""

import re

import frappe

WILLCROWN_BLOCK = "Willcrown Estate Community"


def unit_address(unit: str) -> str:
	data = frappe.db.get_value("Unit", unit, ["building", "unit_label"], as_dict=True)
	if not data:
		return unit
	building = frappe.db.get_value("Building", data.building, ["building_name", "building_type", "display_name", "block"], as_dict=True) if data.building else None
	if not building:
		return unit
	if building.block == WILLCROWN_BLOCK and data.unit_label:
		return f"{willcrown_building(building)}, {data.unit_label}"
	building.building_name = building.display_name or building.building_name
	if building.building_type == "Standalone":
		return building.building_name
	if data.unit_label:
		return f"{building.building_name}, {data.unit_label}"
	return unit


def willcrown_building(building) -> str:
	"""A Willcrown block: "Willcrown Banana (Block 3)", the name from the building, the number from its code WCB<n>."""
	number = re.match(r"WCB(\d+)", building.building_name or "")
	name = f"Willcrown {building.display_name}" if building.display_name else "Willcrown"
	return f"{name} (Block {number.group(1)})" if number else name
