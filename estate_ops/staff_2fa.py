"""Staff two-factor sign-in (Gabriel, 26 Dec, Q63): required for the Estate President, the Estate Administrator and the Finance Office, with an
authenticator app. It is optional for the Estate Office (Frappe asks for it per role, so it cannot be offered person by person: an Estate Office
user who also holds one of the three roles has it), and guards stay on one-time keys.

It is switched on by `estavo_staff_2fa` in the site configuration: provisioning sets it to 1 for every real (non-staging) tenant, so a real estate
cannot go live without it, and leaves the staging sites and the test sites off so they stay easy to use (`ops/tenant.py staff-2fa <tenant> on|off`
changes it). It runs after every migrate and sets two things only:
the site's own two-factor switch (method: authenticator app) and the `two_factor_auth` flag of the three roles. The Auditor's flag is left to the
auditor setup. A person who loses their phone has their secret reset by a System Manager or the Master (User > Reset OTP Secret), which e-mails a new
set-up link."""

import frappe

from estate_ops import roles

CONF = "estavo_staff_2fa"
REQUIRED_ROLES = (roles.PRESIDENT, roles.ADMIN, roles.FINANCE)
METHOD = "OTP App"


def required_here() -> bool:
	return bool(int(frappe.conf.get(CONF) or 0))


def apply():
	"""Set the roles' two-factor flag to what this site requires. Idempotent."""
	if frappe.flags.in_install or not frappe.db.exists("Role", roles.PRESIDENT):
		return
	want = 1 if required_here() else 0
	if want and not frappe.db.get_single_value("System Settings", "enable_two_factor_auth"):
		frappe.db.set_single_value("System Settings", "enable_two_factor_auth", 1)
	if want:
		frappe.db.set_single_value("System Settings", "two_factor_method", METHOD)
	for role in REQUIRED_ROLES:
		if frappe.db.exists("Role", role) and frappe.db.get_value("Role", role, "two_factor_auth") != want:
			frappe.db.set_value("Role", role, "two_factor_auth", want)
