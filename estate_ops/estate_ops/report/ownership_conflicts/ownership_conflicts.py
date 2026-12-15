"""Buildings that break decision 43: an owner on the building and on a unit, or a single-unit building whose owner is
on the unit. Empty when the data is clean."""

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
	wanted["occupant_services_only"] = 0  # decision 45
	# user permissions apply: estate staff see their own estate
	buildings = frappe.get_list("Building", filters=wanted, fields=["name", "company", "building_type", "owner_customer", "owner_contact"], limit_page_length=0, order_by="name")
	own = {}
	for u in frappe.get_all("Unit", or_filters={"owner_customer": ["is", "set"], "owner_contact": ["is", "set"]},
			fields=["name", "building"], limit_page_length=0, order_by="name"):
		own.setdefault(u.building, []).append(u.name)
	rows = []
	for b in buildings:
		units = own.get(b.name)
		if not units:
			continue
		if b.owner_customer or b.owner_contact:
			problem = "Owner on the building and on its units"
		elif b.building_type in ownership.SINGLE_UNIT_TYPES:
			problem = "Single-unit building: the owner is on the unit, not the building"
		else:
			continue
		rows.append({"building": b.name, "company": b.company, "problem": problem, "building_owner": b.owner_customer, "units": ", ".join(units)})
	return columns, rows
