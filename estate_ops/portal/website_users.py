import re

import frappe


def sync_verified_occupants(unit_doc):
	"""Called from Unit.on_update() for every occupant row, since child-table
	rows don't reliably get their own hooks.py doc_events dispatched.

	Portal access is for the **Primary Resident only** (Household and Staff
	members use WhatsApp), so only that row gets a Website User."""
	for row in unit_doc.occupants:
		if row.is_primary and row.whatsapp_verified and row.contact and row.customer and not row.active_to:
			ensure_website_user(row.contact, row.customer)


def ensure_website_user(contact_name: str, customer_name: str):
	"""Creates (if missing) a Website User with the Customer role, linked to
	this Contact/Customer, so the resident can eventually log in to the
	portal. Idempotent — safe to call repeatedly."""
	contact = frappe.get_doc("Contact", contact_name)

	existing_user = frappe.db.get_value("Contact", contact_name, "user")
	if existing_user:
		return existing_user

	real_email = contact.email_id
	is_placeholder = not bool(real_email)
	if is_placeholder:
		domain = _resident_email_domain(customer_name)
		email = f"{_safe_email_local_part(customer_name)}@{domain}"
	else:
		email = real_email

	if frappe.db.exists("User", email):
		user_name = email
	else:
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": contact.first_name or contact.name,
				"last_name": contact.last_name,
				"send_welcome_email": 0,
				"user_type": "Website User",
				"is_placeholder_email": 1 if is_placeholder else 0,
			}
		)
		user.append("roles", {"role": "Customer"})
		user.insert(ignore_permissions=True)
		user_name = user.name

	frappe.db.set_value("Contact", contact_name, "user", user_name)
	return user_name


def _safe_email_local_part(customer_name: str) -> str:
	"""Customer names are free text (e.g. "Mrs. Adebayo", "The Okonkwo
	Family") and Frappe may itself append " - 2" etc. to dedupe — neither
	is a valid email local part as-is. Collapse to a safe slug."""
	slug = re.sub(r"[^a-zA-Z0-9]+", ".", customer_name).strip(".").lower()
	return slug or frappe.generate_hash(length=10)


def _resident_email_domain(customer_name: str) -> str:
	from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

	company = frappe.db.get_value(
		"Unit", {"owner_customer": customer_name}, "company"
	) or frappe.db.get_value("Unit", {"occupant": customer_name}, "company")
	domain = company and get_setting(company, "resident_email_domain")
	return domain or "residents.invalid"
