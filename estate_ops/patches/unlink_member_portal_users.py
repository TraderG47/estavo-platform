"""Release 05h bug: the Website User of a household was created from the
*Customer's* name, so every verified member of TEST-01 pointed at the same user and
the portal sometimes resolved the user to a Household member ("Portal access is
available to the primary resident only" for the actual Primary Resident).

Portal access is the Primary Resident's alone: unlink the user from every Contact
that is not an active Primary Resident, so each portal user belongs to exactly one
Contact. (Users are not deleted; a user left with no Contact is disabled.)
"""

import frappe


def execute():
	today = frappe.utils.today()
	primaries = set(
		frappe.db.sql(
			"""select contact from `tabUnit Occupant` where parenttype = 'Unit' and is_primary = 1
			and (active_from is null or active_from <= %s) and (active_to is null or active_to >= %s)""",
			(today, today),
			pluck=True,
		)
	)
	for contact in frappe.get_all("Contact", filters={"user": ["is", "set"]}, fields=["name", "user"]):
		if contact.name in primaries:
			continue
		user = contact.user
		has_occupancy = frappe.db.exists("Unit Occupant", {"contact": contact.name, "parenttype": "Unit"})
		if not has_occupancy:
			continue  # not a resident record (e.g. staff or system Contact): leave alone
		frappe.db.set_value("Contact", contact.name, "user", None, update_modified=False)
		still_used = frappe.db.exists("Contact", {"user": user})
		if not still_used and frappe.db.exists("User", user):
			frappe.db.set_value("User", user, "enabled", 0)
	frappe.clear_cache()
