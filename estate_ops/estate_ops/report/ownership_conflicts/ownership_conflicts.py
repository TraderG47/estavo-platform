"""Buildings that break decision 43: an owner on the building and on a unit, or a building owner on a single-unit
building. Empty when the data is clean."""

import frappe

from estate_ops.utils import ownership


def execute(filters=None):
	columns = [
		{"fieldname": "building", "label": "Building", "fieldtype": "Link", "options": "Building", "width": 130},
		{"fieldname": "company", "label": "Estate", "fieldtype": "Link", "options": "Company", "width": 160},
		{"fieldname": "problem", "label": "Problem", "fieldtype": "Data", "width": 300},
		{"fieldname": "building_owner", "label": "Building owner", "fieldtype": "Link", "options": "Customer", "width": 180},
		{"fieldname": "units", "label": "Units with their own owner", "fieldtype": "Data", "width": 320},
	]
	wanted = {"company": filters.company} if filters and filters.get("company") else {}
	# user permissions apply: estate staff see their own estate
	buildings = frappe.get_list("Building", filters=wanted, fields=["name", "company", "building_type", "owner_customer", "owner_contact"], limit_page_length=0, order_by="name")
	rows = []
	for b in buildings:
		if not (b.owner_customer or b.owner_contact):
			continue
		own = ownership.units_with_owner(b.name)
		single = b.building_type in ownership.SINGLE_UNIT_TYPES or frappe.db.count("Unit", {"building": b.name}) == 1
		problems = (["Owner on the building and on its units"] if own else []) + (["Building owner on a single-unit building"] if single else [])
		if problems:
			rows.append({"building": b.name, "company": b.company, "problem": "; ".join(problems), "building_owner": b.owner_customer, "units": ", ".join(own)})
	return columns, rows
