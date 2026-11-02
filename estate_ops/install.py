import frappe


def after_install():
	enable_two_factor_auth()
	disable_signup()


def enable_two_factor_auth():
	frappe.db.set_single_value("System Settings", "enable_two_factor_auth", 1)


def disable_signup():
	# No self-registration — every resident is pre-provisioned by estate
	# staff (bulk import or the Onboard Resident action).
	frappe.db.set_single_value("Website Settings", "disable_signup", 1)
