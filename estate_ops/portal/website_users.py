import frappe


def sync_verified_occupants(unit_doc):
	"""Called from Unit.on_update() for every occupant row, since child-table
	rows don't reliably get their own hooks.py doc_events dispatched."""
	for row in unit_doc.occupants:
		if not row.whatsapp_verified or not row.contact:
			continue
		customer = frappe.db.get_value(
			"Dynamic Link",
			{
				"parenttype": "Contact",
				"parent": row.contact,
				"link_doctype": "Customer",
			},
			"link_name",
		)
		if customer:
			ensure_website_user(row.contact, customer)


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
		email = f"{customer_name}@{domain}"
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


def _resident_email_domain(customer_name: str) -> str:
	company = frappe.db.get_value(
		"Unit", {"owner": customer_name}, "company"
	) or frappe.db.get_value("Unit", {"occupant": customer_name}, "company")
	domain = company and frappe.db.get_value("Company", company, "resident_email_domain")
	return domain or "residents.invalid"
