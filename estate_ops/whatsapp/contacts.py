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


def resolve_sender(wa_id: str):
	"""Resolves an inbound WhatsApp sender to (contact, customer).

	Returns (None, None) if there's no currently active, registered
	occupant for this number. Phone numbers get reused after a resident
	moves out, so matching on mobile_no alone isn't enough — a stale
	Contact record for the old occupant could still have the same number.
	Only a currently-active Unit Occupant row counts as registered; this is
	what stops a new number-holder from ever seeing a previous occupant's
	data.
	"""
	target = normalize_phone(wa_id)
	if not target:
		return None, None

	candidates = frappe.get_all(
		"Contact", filters=[["mobile_no", "like", f"%{target}"]], pluck="name"
	)
	matching_contacts = [
		name
		for name in candidates
		if normalize_phone(frappe.db.get_value("Contact", name, "mobile_no") or "") == target
	]
	for contact in matching_contacts:
		customer = active_customer_for_contact(contact)
		if customer:
			return contact, customer
	return None, None
