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


def reset(email: str, reason: str, by: str = "operator") -> dict:
	"""Reset one staff member's authenticator (a lost or replaced phone). Run by `ops/tenant.py staff-2fa-reset`, after Flexsource has checked who is
	asking: it calls the person back on the number already on file, and for an Estate President also confirms with a second estate officer (A11).
	Frappe clears the person's secret and e-mails them; the Estate Presidents are e-mailed too; the action is written to the Master action log with its
	reason. Nothing secret is returned or printed: the next sign-in shows the person a new QR code."""
	import json

	from frappe.twofactor import reset_otp_secret

	from estate_ops import master

	reason = " ".join((reason or "").split())
	if len(reason) < 5:
		frappe.throw("A reason is required (who asked, and how they were identified).")
	user = frappe.db.get_value("User", {"email": email, "enabled": 1}, "name")
	if not user or frappe.db.get_value("User", user, "user_type") != "System User":
		frappe.throw(f"No enabled staff user has the e-mail address {email}.")
	reset_otp_secret(user)
	master.log_action("Staff two-factor reset", target=user, reason=reason, details=json.dumps({"by": by, "roles": sorted(set(frappe.get_roles(user)) & set(REQUIRED_ROLES))}))
	presidents = frappe.get_all("Has Role", filters={"role": roles.PRESIDENT, "parenttype": "User"}, pluck="parent")
	emails = sorted({e for e in (frappe.db.get_value("User", p, "email") for p in presidents if p not in ("Administrator", "Guest") and frappe.db.get_value("User", p, "enabled"))
	                 if e and not e.endswith(".example")})
	if emails:
		frappe.sendmail(recipients=emails, subject="A staff member's two-factor sign-in was reset",
		                message=f"Flexsource reset the authenticator of {frappe.db.get_value('User', user, 'full_name') or user} ({email}) on {frappe.utils.nowdate()}. "
		                        "They will be shown a new QR code at their next sign-in. If you did not expect this, write to support@flexsourceltd.com at once.",
		                now=True)
	return {"user": user, "reset": True, "estate_presidents_told": len(emails)}
