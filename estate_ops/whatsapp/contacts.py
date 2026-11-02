import frappe


def normalize_phone(phone: str) -> str:
	"""Keep digits only, then take the last 10 — enough to match a Nigerian
	local number regardless of how the country code / leading zero / '+' /
	spaces were entered in Contact.mobile_no vs. what WhatsApp sends us.
	"""
	digits = "".join(ch for ch in phone if ch.isdigit())
	return digits[-10:] if len(digits) >= 10 else digits


def find_contact_by_phone(wa_id: str):
	"""Returns the Contact name for a WhatsApp sender's phone number, or
	None if no registered Contact matches."""
	target = normalize_phone(wa_id)
	if not target:
		return None

	candidates = frappe.get_all(
		"Contact", filters=[["mobile_no", "like", f"%{target}"]], pluck="name"
	)
	for name in candidates:
		mobile_no = frappe.db.get_value("Contact", name, "mobile_no")
		if mobile_no and normalize_phone(mobile_no) == target:
			return name
	return None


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
