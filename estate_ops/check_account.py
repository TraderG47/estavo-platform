"""The check account: how the automated checks (ops/check_stack.sh, ops/clickthrough.sh) sign in, so that they never use a Master link.

A Master link mails alerts@ every time it is used. Checks that used one sent it several times a day, which teaches everyone to ignore the one alert that matters.
So the checks sign in as **estavo-check@estavo.example**: a System Manager user, therefore an admin-only account (refused on the public path, accepted on the
admin channel), that exists ONLY on staging tenants. On any other site the account is never made, and is disabled if it somehow exists. Its password lives in
`secrets/checks/<site>.check` on the ops host (outside the folders the shared backend mounts) and is set from there through standard input, never through a command
line. Master links stay for people, and each use of one still alerts, with no exemption by reason or by source address."""
import sys

import frappe

EMAIL = "estavo-check@estavo.example"
ROLE = "System Manager"
MIN_LENGTH = 24


def is_staging() -> bool:
	return bool(int(frappe.conf.get("estavo_staging") or 0))


def apply():
	"""after_migrate: the account exists and is enabled on a staging site; on any other site it is never created and is disabled if found."""
	if frappe.flags.in_install:
		return
	try:
		_apply()
	except Exception:  # a check account that cannot be made must never stop a migrate: the checks say so (no account), and the error is logged
		frappe.log_error(title="ESTAVO check account could not be set up")


def _apply():
	exists = frappe.db.exists("User", EMAIL)
	if is_staging():
		if not exists:
			frappe.get_doc({"doctype": "User", "email": EMAIL, "first_name": "ESTAVO checks", "send_welcome_email": 0, "enabled": 1, "user_type": "System User",
				"roles": [{"role": ROLE}]}).insert(ignore_permissions=True)
		elif not frappe.db.get_value("User", EMAIL, "enabled"):
			frappe.db.set_value("User", EMAIL, "enabled", 1)
	elif exists and frappe.db.get_value("User", EMAIL, "enabled"):
		frappe.db.set_value("User", EMAIL, "enabled", 0)
		frappe.db.commit()


def set_password():
	"""bench execute, the new password on standard input (never on a command line). Refused unless this is a staging site."""
	from frappe.utils.password import update_password

	if not is_staging():
		frappe.throw("The check account exists on staging tenants only.", frappe.PermissionError)
	password = sys.stdin.read().strip()
	if len(password) < MIN_LENGTH:
		frappe.throw("The password is too short.")
	apply()
	update_password(EMAIL, password, logout_all_sessions=True)
	frappe.db.commit()
	print("check account password set")
