"""Phase 3 gave the Security Gate Role a home_page (/gate), which sent every
user who merely *holds* that role (e.g. the site owner) to /gate after login.
Landing is now decided by portal/landing.py; make sure no Role keeps a
home_page of ours (the fixture also sets it empty)."""

import frappe


def execute():
	for role in ("Security Gate", "Estate Administrator", "Estate Office", "Finance Office"):
		if frappe.db.exists("Role", role):
			frappe.db.set_value("Role", role, "home_page", "")
	frappe.clear_cache()
