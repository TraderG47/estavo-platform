"""Occupancy model, data side (runs AFTER the model sync).

1. Recompute every Unit's derived fields (billed occupant, status, owner-occupier).
2. Portal access is the Primary Resident's only: disable the Website Users of
   Household/Staff members.
3. Mark current occupants' Contacts as Residents (Former Resident is set by Move-out).
4. TEST-01: TEST Resident is the Primary Resident and the owner of TEST Building 1
   (an owner-occupier); Test Occupant Two stays Household.
"""

import frappe


def execute():
	# Custom fields (Contact.estate_resident_status ...) come from the app's fixtures,
	# which `bench migrate` normally syncs only AFTER post-model-sync patches.
	from frappe.utils.fixtures import sync_fixtures

	sync_fixtures("estate_ops")
	_test_building_owner()

	for name in frappe.get_all("Unit", pluck="name"):
		unit = frappe.get_doc("Unit", name)
		try:
			unit.save(ignore_permissions=True)
		except frappe.ValidationError:
			# e.g. legacy data with two primaries: leave for the office to fix, don't block the migrate
			frappe.log_error(title="occupancy_model_data: unit not re-saved", message=name)

	members = frappe.db.sql(
		"""select distinct c.user from `tabUnit Occupant` uo join `tabContact` c on c.name = uo.contact
		where uo.parenttype = 'Unit' and uo.is_primary = 0 and c.user is not null and c.user != ''""",
		pluck=True,
	)
	primaries = set(
		frappe.db.sql(
			"""select distinct c.user from `tabUnit Occupant` uo join `tabContact` c on c.name = uo.contact
			where uo.parenttype = 'Unit' and uo.is_primary = 1""",
			pluck=True,
		)
	)
	for user in members:
		if user not in primaries and frappe.db.exists("User", user):
			frappe.db.set_value("User", user, "enabled", 0)

	frappe.db.sql(
		"""update `tabContact` set estate_resident_status = 'Resident'
		where ifnull(estate_resident_status, '') = ''
			and name in (select contact from `tabUnit Occupant` where parenttype = 'Unit')"""
	)
	frappe.clear_cache()


def _test_building_owner():
	if not frappe.db.exists("Unit", "TEST-01"):
		return
	primary = frappe.db.get_value(
		"Unit Occupant", {"parent": "TEST-01", "parenttype": "Unit", "is_primary": 1}, ["contact", "customer"], as_dict=True
	)
	building = frappe.db.get_value("Unit", "TEST-01", "building")
	if primary and building:
		frappe.db.set_value("Building", building, {"owner_contact": primary.contact, "owner_customer": primary.customer})
