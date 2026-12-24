import frappe


def after_install():
	set_regional_defaults()
	from estate_ops.branding import ensure_mail_defaults

	ensure_mail_defaults()
	enable_two_factor_auth()
	disable_signup()
	set_password_policy()
	set_session_expiry()
	enable_login_with_email_link()
	from estate_ops.master import ensure_master_user

	ensure_master_user()  # completed by after_migrate once the fixtures' roles exist


def enable_two_factor_auth():
	frappe.db.set_single_value("System Settings", "enable_two_factor_auth", 1)


def disable_signup():
	# No self-registration — every resident is pre-provisioned by estate
	# staff (bulk import or the Onboard Resident action).
	frappe.db.set_single_value("Website Settings", "disable_signup", 1)


def set_password_policy():
	# Frappe defaults these to sensible values already (enabled, score 2) —
	# set explicitly so it's not dependent on future Frappe defaults
	# changing underneath us.
	frappe.db.set_single_value("System Settings", "enable_password_policy", 1)
	frappe.db.set_single_value("System Settings", "minimum_password_score", "2")


def set_session_expiry():
	# Frappe's own default, 170:00 (~7 days), set explicitly. It must stay at or above 168 hours so a 7-day guard
	# session is not cut short (access/guard_keys.py, docs/access-codes.md); 72:00 made the setup wizard fail.
	frappe.db.set_single_value("System Settings", "session_expiry", "170:00")


def enable_login_with_email_link():
	# LOGIN (WhatsApp) reuses this core mechanism directly (see
	# whatsapp/auth_links.py) — this is what also makes the *email* version
	# of the same link available at /login for anyone with a real address.
	frappe.db.set_single_value("System Settings", "login_with_email_link", 1)
	frappe.db.set_single_value("System Settings", "login_with_email_link_expiry", 10)


def set_regional_defaults():
	"""Frappe stores naive datetimes in the *system* time zone, and the setup
	wizard/sites created without it default to Asia/Kolkata. Every estate runs on
	Lagos time (codes' valid-until, reports, scheduler cron times)."""
	frappe.db.set_single_value(
		"System Settings",
		{"time_zone": "Africa/Lagos", "country": "Nigeria", "date_format": "dd-mm-yyyy"},
	)
