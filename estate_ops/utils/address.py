"""One address string for a unit, used in WhatsApp replies, invoices, statements,
the gate page and reports (spec §1): "House 5" for a Standalone building,
"House 17, Unit 2" for a Terrace, "House 18, Flat 2" for Flats."""

import frappe


def unit_address(unit: str) -> str:
	data = frappe.db.get_value("Unit", unit, ["building", "unit_label"], as_dict=True)
	if not data:
		return unit
	building = frappe.db.get_value("Building", data.building, ["building_name", "building_type", "display_name", "block"], as_dict=True) if data.building else None
	if not building:
		return unit
	building.building_name = building.display_name or building.building_name
	if building.building_type == "Standalone":
		return building.building_name
	if data.unit_label:
		return f"{building.building_name}, {data.unit_label}"
	return unit

