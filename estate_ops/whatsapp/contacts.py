import frappe
from frappe.utils import today


def normalize_phone(phone: str) -> str:
	"""Keep digits only, then take the last 10 — enough to match a Nigerian
	local number regardless of how the country code / leading zero / '+' /
	spaces were entered in Contact.mobile_no vs. what WhatsApp sends us.
	"""
	digits = "".join(ch for ch in phone if ch.isdigit())
	return digits[-10:] if len(digits) >= 10 else digits


def active_customer_for_contact(contact_name: str):
	"""The customer from this Contact's currently-active Unit Occupant row
	(first match if there's more than one active occupancy) — the single
	source of truth for "which Customer does this person's occupancy bill
	to," used by both the WhatsApp webhook and the portal. Returns None if
	there's no currently-active occupancy."""
	today_ = today()
	row = frappe.db.sql(
		"""
		select customer
		from `tabUnit Occupant`
		where parenttype = 'Unit'
			and contact = %(contact)s
			and (active_from is null or active_from <= %(today)s)
			and (active_to is null or active_to >= %(today)s)
		limit 1
		""",
		{"contact": contact_name, "today": today_},
		as_dict=True,
	)
	return row[0].customer if row else None


def _matching_current_contacts(candidates, target):
	"""Contacts whose number is `target`. A Former Resident (moved out) never
	matches: their number is treated as unregistered."""
	return [
		name
		for name in candidates
		if normalize_phone(frappe.db.get_value("Contact", name, "mobile_no") or "") == target
		and frappe.db.get_value("Contact", name, "estate_resident_status") != "Former Resident"
	]


def resolve_landlord(wa_id: str):
	"""(contact, owner_customer) for a non-resident landlord's number (a Contact on
	Building.owner_contact with no current occupancy), else (None, None)."""
	target = normalize_phone(wa_id)
	if not target:
		return None, None
	candidates = frappe.get_all("Contact", filters=[["mobile_no", "like", f"%{target}"]], pluck="name")
	for name in _matching_current_contacts(candidates, target):
		customer = frappe.db.get_value("Building", {"owner_contact": name}, "owner_customer")
		if not customer:
			from estate_ops.portal import landlord

			units = landlord.owned_units(name)  # a unit's own owner, with the landlord portal on
			customer = units[0].customer if units else None
		if customer:
			return name, customer
	return None, None


def resolve_active_occupant_row(wa_id: str):
	"""Returns the currently-active Unit Occupant row (as a dict: name,
	unit, contact, customer, whatsapp_verified, whatsapp_verified_on) for
	this WhatsApp number, or None if there's no currently-active occupancy
	at all. Doesn't care whether whatsapp_verified is set — that's a
	separate axis callers branch on themselves (the whole point of keeping
	this distinct from "unknown/moved-out" is the self-verification flow:
	an active-but-unverified number must get a confirmation prompt, not
	the same flat refusal a genuinely unregistered number gets).

	Only a currently-active Unit Occupant row is considered at all; this is
	what stops a new number-holder (phone numbers get recycled) from ever
	being matched to a previous occupant's row.
	"""
	target = normalize_phone(wa_id)
	if not target:
		return None

	candidates = frappe.get_all(
		"Contact", filters=[["mobile_no", "like", f"%{target}"]], pluck="name"
	)
	matching_contacts = _matching_current_contacts(candidates, target)
	if not matching_contacts:
		return None

	today_ = today()
	rows = frappe.db.sql(
		"""
		select uo.name, uo.parent as unit, uo.contact, uo.customer, uo.role, uo.is_primary,
			uo.whatsapp_verified, uo.whatsapp_verified_on
		from `tabUnit Occupant` uo
		where uo.parenttype = 'Unit'
			and uo.contact in %(contacts)s
			and (uo.active_from is null or uo.active_from <= %(today)s)
			and (uo.active_to is null or uo.active_to >= %(today)s)
		limit 1
		""",
		{"contacts": matching_contacts, "today": today_},
		as_dict=True,
	)
	return rows[0] if rows else None


def resolve_sender(wa_id: str):
	"""Resolves an inbound WhatsApp sender to (contact, customer) —
	**only** for a currently-active, WhatsApp-verified occupant. An active
	but unverified occupant still returns (None, None) here; the webhook
	routes those to the self-verification flow instead
	(whatsapp/verification.py), not to normal command dispatch.
	"""
	row = resolve_active_occupant_row(wa_id)
	if row and row.whatsapp_verified:
		return row.contact, row.customer
	return None, None


def active_contact_for_phone(phone: str, exclude: str = None):
	"""The name of a Contact (other than `exclude`) that already has this phone number
	and is not a Former Resident, else None. One phone number, one active Contact."""
	target = normalize_phone(phone or "")
	if len(target) < 10:
		return None
	for row in frappe.get_all("Contact Phone", filters=[["phone", "like", f"%{target}"]], fields=["parent", "phone"]):
		if row.parent == exclude or normalize_phone(row.phone) != target:
			continue
		if frappe.db.get_value("Contact", row.parent, "estate_resident_status") != "Former Resident":
			return row.parent
	return None


def block_duplicate_contact(doc, method=None):
	"""Contact before_insert: refuse a second Contact for a phone number that already
	belongs to an active Contact (onboarding, ADD, imports all go through here)."""
	# Frappe auto-creates a Contact for every new User; when that User already belongs
	# to one of our Contacts it would be a second Contact for the same person
	# ("TEST Resident-1"). create_contact swallows DuplicateEntryError.
	if doc.get("user"):
		linked = frappe.db.get_value("Contact", {"user": doc.user, "estate_resident_status": ["!=", "Former Resident"]}, "name")
		if linked and linked != doc.name:
			frappe.throw(f"User {doc.user} already belongs to Contact {linked}.", frappe.DuplicateEntryError)
	for row in doc.get("phone_nos") or []:
		existing = active_contact_for_phone(row.phone, exclude=doc.name)
		if existing:
			frappe.throw(
				f"This phone number already belongs to the active Contact {existing}. Use that Contact instead of creating a second one.",
				frappe.DuplicateEntryError,
			)
