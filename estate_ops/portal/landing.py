"""Where a user lands after login (spec: staff -> /desk, residents ->
/my-estate, guards -> /gate).

Frappe's own order (frappe.website.utils.get_home_page) is: the first of the
user's roles that has Role.home_page set, then Portal Settings'
default_portal_home, then the `get_website_user_home_page` hook, then Website
Settings. A *role-level* home page therefore can't express "only users whose
ONLY role is Security Gate": anyone who merely also holds the role (e.g. the
site owner, who holds every estate role) is sent to /gate. So no Role has a
home_page; this hook decides from the whole role set instead.
"""

import frappe

STAFF_ROLES = {"System Manager", "Estate Administrator", "Estate President", "Estate Office", "Finance Office"}
# Roles every user gets automatically or by user type; they don't make anyone "more than a guard".
AUTOMATIC_ROLES = {"All", "Guest", "Desk User"}


def get_home_page(user: str):
	"""Hook: `get_website_user_home_page`. Return a path, or None for Frappe's default."""
	roles = set(frappe.get_roles(user)) - AUTOMATIC_ROLES
	if roles & STAFF_ROLES:
		return "/desk"
	if roles == {"Security Gate"}:
		return "/gate"
	if "Customer" in roles:
		return "/my-estate"
	return None
