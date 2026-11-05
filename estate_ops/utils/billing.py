"""Billing routing (spec section 4).

* **Occupant-billed** charges go to the Primary Resident's Customer.
* **Owner-billed** charges go to the Building owner's Customer.
* An owner-occupier (the Primary Resident is also the Building owner) gets both
  kinds on ONE account: both resolve to the same Customer.
* The per-fee `billed_party` setting (Occupant / Owner) and the per-unit
  `Unit Charge Setting` overrides stay as specified in the spec (section 8; Phase 4):
  they decide *which* of the two a given charge uses. This module only answers
  "who is the occupant / owner Customer of this unit".
* A Former Resident's Customer is never billed again.
"""

import frappe

OCCUPANT, OWNER = "Occupant", "Owner"


def _unit_facts(unit: str):
	return frappe.db.get_value(
		"Unit",
		unit,
		["occupant", "owner_customer", "owner_occupied", "building"],
		as_dict=True,
	)


def occupant_customer(unit: str):
	return _unit_facts(unit).occupant or None


def owner_customer(unit: str):
	facts = _unit_facts(unit)
	if facts.owner_occupied and facts.occupant:
		return facts.occupant  # one account for an owner-occupier
	return facts.owner_customer or frappe.db.get_value("Building", facts.building, "owner_customer") or None


def billed_customer(unit: str, billed_party: str):
	"""The Customer a fee with this `billed_party` is charged to for this unit, or
	None if there is nobody to bill (vacant unit for an occupant-billed fee, or a
	Former Resident)."""
	if billed_party not in (OCCUPANT, OWNER):
		frappe.throw(f"billed_party must be '{OCCUPANT}' or '{OWNER}', not {billed_party!r}")
	customer = occupant_customer(unit) if billed_party == OCCUPANT else owner_customer(unit)
	return customer if customer and is_billable(customer) else None


def is_billable(customer: str) -> bool:
	"""False for a Customer whose resident has moved out: no new invoices, no
	subscriptions, excluded from levy runs."""
	return not frappe.db.get_value("Customer", customer, "moved_out")
