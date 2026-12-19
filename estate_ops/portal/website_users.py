import re

import frappe


def sync_verified_occupants(unit_doc):
	"""Called from Unit.on_update() for every occupant row, since child-table
	rows don't reliably get their own hooks.py doc_events dispatched.

	Portal access is for the **Primary Resident and the Deputy only** (Household and Staff
	are codes-only, on WhatsApp), so only those rows get a Website User; anyone who stops
	being one of the two (a Deputy removed, a Primary demoted to Household) loses the login."""
	from estate_ops.access.deputy import is_active_row

	for row in unit_doc.occupants:
		if not row.contact:
			continue
		if row.role in ("Primary Resident", "Deputy") and row.whatsapp_verified and row.customer and is_active_row(row):
			ensure_website_user(row.contact, row.customer)
		elif row.role in ("Household", "Staff") and is_active_row(row):
			revoke_portal_login(row.contact)


def revoke_portal_login(contact_name: str):
	"""Disables the resident Website User of a Contact who is no longer Primary Resident or
	Deputy (never a staff login)."""
	from estate_ops.portal import landlord

	if landlord.is_portal_landlord(contact_name):  # their login is also their landlord login
		return
	user = frappe.db.get_value("Contact", contact_name, "user")
	if user and not is_staff_user(user) and frappe.db.get_value("User", user, "enabled"):
		frappe.db.set_value("User", user, "enabled", 0)
		frappe.cache.hdel("home_page", user)


def ensure_website_user(contact_name: str, customer_name: str, portal_role: str = "Resident"):
	"""Creates (if missing) a Website User with the Customer role, linked to
	this Contact/Customer, so the resident can eventually log in to the
	portal. Idempotent — safe to call repeatedly."""
	contact = frappe.get_doc("Contact", contact_name)

	existing_user = frappe.db.get_value("Contact", contact_name, "user")
	if existing_user and not is_staff_user(existing_user):
		if not frappe.db.get_value("User", existing_user, "enabled"):
			frappe.db.set_value("User", existing_user, "enabled", 1)  # re-promoted: the login comes back
		add_portal_role(existing_user, portal_role)
		return existing_user
	if existing_user and not frappe.db.get_value("Contact", contact_name, "staff_user"):
		# The Contact was linked to a staff login: remember it as the staff login
		# and give the resident a separate Website User (spec 7a).
		frappe.db.set_value("Contact", contact_name, "staff_user", existing_user)

	real_email = contact.email_id
	if real_email and is_staff_user(real_email):  # never reuse or alter a staff User
		real_email = None
	is_placeholder = not bool(real_email)
	if is_placeholder:
		domain = _resident_email_domain(customer_name)
		email = f"{_safe_email_local_part(customer_name)}@{domain}"
	else:
		email = real_email

	if is_placeholder and frappe.db.exists("User", email):
		# One login per person: the Primary Resident and the Deputy share a Customer, so
		# the second one gets their own address, never the other's login.
		holder = frappe.db.get_value("Contact", {"user": email}, "name")
		if holder and holder != contact_name:
			email = f"{_safe_email_local_part(customer_name)}.{_safe_email_local_part(contact_name)}@{domain}"
	if frappe.db.exists("User", email) and not is_staff_user(email):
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
	add_portal_role(user_name, portal_role)
	return user_name


def add_portal_role(user: str, role: str):
	"""Resident and Landlord are portal roles (spec 10); one person may hold both. Never on a staff login."""
	from estate_ops import roles

	if role not in roles.PORTAL_ROLES or is_staff_user(user) or not frappe.db.exists("Role", role):
		return
	if not frappe.db.exists("Has Role", {"parent": user, "parenttype": "User", "role": role}):
		doc = frappe.get_doc("User", user)
		doc.append("roles", {"role": role})
		doc.flags.ignore_permissions = True
		doc.save()


def is_staff_user(user: str) -> bool:
	"""A desk login (System User) or anyone holding an estate staff role."""
	if not user or not frappe.db.exists("User", user):
		return False
	if frappe.db.get_value("User", user, "user_type") == "System User":
		return True
	staff = ("Estate Administrator", "Estate President", "Estate Office", "Finance Office", "System Manager")
	return bool(frappe.db.exists("Has Role", {"parent": user, "parenttype": "User", "role": ["in", staff]}))


def _safe_email_local_part(customer_name: str) -> str:
	"""Customer names are free text (e.g. "Mrs. Adebayo", "The Okonkwo
	Family") and Frappe may itself append " - 2" etc. to dedupe — neither
	is a valid email local part as-is. Collapse to a safe slug."""
	slug = re.sub(r"[^a-zA-Z0-9]+", ".", customer_name).strip(".").lower()
	return slug or frappe.generate_hash(length=10)


def _resident_email_domain(customer_name: str) -> str:
	from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

	from estate_ops.utils.ownership import owned

	owns = owned(customer=customer_name)
	company = (owns[0].company if owns else None) or frappe.db.get_value("Unit", {"occupant": customer_name}, "company")
	domain = company and get_setting(company, "resident_email_domain")
	return domain or "residents.example"  # .invalid is refused for a User outside tests
