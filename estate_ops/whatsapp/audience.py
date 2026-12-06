"""Who is this WhatsApp sender, for menu purposes (spec sections 1-3).

* primary:  the Primary Resident of a unit: key user and admin of *that unit only*.
* member:   a Household or Staff member of a unit.
* landlord: the Building owner (a Contact on Building.owner_contact) who does not
            live in a unit: not a household member, no access-code rights.
* None:     unregistered (including Former Residents).

A resident landlord is simply the Primary Resident of the unit they live in; they
get no admin rights in the other units of their building because they have no
occupancy row there.
"""

import frappe

from estate_ops.access import service
from estate_ops.portal import landlord

PRIMARY, MEMBER, LANDLORD = "primary", "member", "landlord"

LANDLORD_DECLINE = "Access codes and household management are handled by the resident of each unit."
PORTAL_DECLINE = "Portal access is available to the primary resident and the deputy only."


def is_former_resident(contact: str) -> bool:
	return frappe.db.get_value("Contact", contact, "estate_resident_status") == "Former Resident"


def landlord_customer(contact: str):
	"""The owner-billed Customer of a non-resident landlord, or None."""
	if is_former_resident(contact):
		return None
	customer = frappe.db.get_value("Building", {"owner_contact": contact}, "owner_customer")
	if customer:
		return customer
	units = landlord.owned_units(contact)  # a unit's own owner, with the landlord portal on
	return units[0].customer if units else None


def is_landlord(contact: str) -> bool:
	if is_former_resident(contact):
		return False
	return bool(frappe.db.exists("Building", {"owner_contact": contact})) or landlord.is_portal_landlord(contact)


def audience_for(contact: str, customer: str | None):
	if is_former_resident(contact):
		return None
	occ = service.get_occupancy(contact, customer)
	if occ:
		return PRIMARY if (occ.is_primary or occ.role == "Deputy") else MEMBER  # the Deputy runs the household too
	# No active occupancy for this Customer: is this the owner (landlord)?
	if is_landlord(contact) and not service.get_occupancy(contact, None):
		return LANDLORD
	return None


def primary_first_name(unit: str):
	row = frappe.db.sql(
		"""
		select c.first_name from `tabUnit Occupant` uo join `tabContact` c on c.name = uo.contact
		where uo.parenttype = 'Unit' and uo.parent = %s and uo.is_primary = 1
			and (uo.active_from is null or uo.active_from <= curdate())
			and (uo.active_to is null or uo.active_to >= curdate())
		limit 1
		""",
		unit,
	)
	return row[0][0] if row else None


def decline_message(audience: str, area: str, contact: str, customer: str | None) -> str:
	"""The reply for a command outside this audience's menu. `area` is
	billing / household / portal."""
	if audience == LANDLORD:
		return LANDLORD_DECLINE
	if area == "portal":
		return PORTAL_DECLINE
	occ = service.get_occupancy(contact, customer)
	unit = occ.unit if occ else "your home"
	if area == "issues":
		from estate_ops.utils.address import unit_address

		return f"Issues for {unit_address(unit) if occ else unit} are raised by the primary resident or deputy."
	if area == "deputy":
		return "Only the primary resident can appoint or remove a deputy."
	first = occ and primary_first_name(occ.unit)
	if area == "billing":
		who = f"the primary resident, {first}" if first else "the primary resident"
		return f"Billing and payments for {unit} are managed by {who}. Please ask them, or contact the estate office."
	return (
		f"Only the primary resident, {first}, can view or manage household members."
		if first
		else "Only the primary resident can view or manage household members."
	)
