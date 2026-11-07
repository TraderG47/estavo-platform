"""Staff account rules (spec §7): user types and no mixing of staff and resident roles."""

import frappe
from frappe import _

DESK_ROLES = {"Estate Manager", "Estate Office", "Estate Accountant", "System Manager"}
AUTOMATIC_ROLES = {"All", "Guest", "Desk User"}


def validate_user(doc, method=None):
	"""Hook on User.validate.

	- Estate Manager / Office / Accountant and System Manager are System Users (desk).
	- A user whose only role is Security Gate is a Website User (no desk).
	- A staff or guard login never also holds the resident (Customer) role: staff who
	  live in the estate get a separate resident login (spec 7a).
	"""
	if doc.name == "Administrator" or frappe.flags.in_install:
		return
	roles = {r.role for r in doc.get("roles") or []} - AUTOMATIC_ROLES
	staff = roles & DESK_ROLES
	if staff and doc.user_type != "System User":
		frappe.throw(_("{0} must be a System User (desk login).").format(", ".join(sorted(staff))))
	if roles == {"Security Gate"} and doc.user_type != "Website User":
		frappe.throw(_("Security Gate users are Website Users (no desk access)."))
	if (staff or "Security Gate" in roles) and "Customer" in roles:
		frappe.throw(
			_("A staff or gate login can't also hold the resident (Customer) role. Staff who live in the estate use a separate resident login.")
		)
