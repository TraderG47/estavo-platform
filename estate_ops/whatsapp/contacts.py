import frappe
from frappe.utils import today


def normalize_phone(phone: str) -> str:
	"""Keep digits only, then take the last 10 — enough to match a Nigerian
	local number regardless of how the country code / leading zero / '+' /
	spaces were entered in Contact.mobile_no vs. what WhatsApp sends us.
	"""
	digits = "".join(ch for ch in phone if ch.isdigit())
	return digits[-10:] if len(digits) >= 10 else digits


def find_contact_by_phone(wa_id: str):
	"""Returns the Contact name for a WhatsApp sender's phone number, or
	None if no *currently active* registered Contact matches.

	Phone numbers get reused after a resident moves out, so matching on
	mobile_no alone isn't enough — a stale Contact record for the old
	occupant could still have the same number. Only a Contact with at
	least one currently-active Unit Occupant row counts as registered;
	this is what stops a new number-holder from ever seeing a previous
	occupant's data.
	"""
	target = normalize_phone(wa_id)
	if not target:
		return None

	candidates = frappe.get_all(
		"Contact", filters=[["mobile_no", "like", f"%{target}"]], pluck="name"
	)
	matching = [
		name
		for name in candidates
		if normalize_phone(frappe.db.get_value("Contact", name, "mobile_no") or "") == target
	]
	for contact in matching:
		if _has_active_occupancy(contact):
			return contact
	return None


def _has_active_occupancy(contact_name: str) -> bool:
	today_ = today()
	rows = frappe.get_all(
		"Unit Occupant",
		filters={"contact": contact_name, "parenttype": "Unit"},
		fields=["active_from", "active_to"],
	)
	for row in rows:
		if row.active_to and row.active_to < today_:
			continue
		if row.active_from and row.active_from > today_:
			continue
		return True
	return False


def get_linked_customer(contact_name: str):
	"""Returns the Customer name linked to a Contact via its dynamic links,
	or None if the Contact isn't linked to any Customer."""
	return frappe.db.get_value(
		"Dynamic Link",
		{
			"parenttype": "Contact",
			"parent": contact_name,
			"link_doctype": "Customer",
		},
		"link_name",
	)
