"""Real users for permission and visibility tests.

A permission test must run as the role it is about, never as Administrator (Administrator passes every check, so a
test that only passes as Administrator proves nothing). ``make_user`` creates a genuine User holding exactly one role
and ``as_user`` runs a block as that user, putting Administrator back afterwards."""

from contextlib import contextmanager

import frappe
from frappe.utils import add_days, nowdate

WEBSITE_ROLES = {"Security Gate", "Customer"}


def make_user(role: str, **extra) -> str:
	"""A new enabled User with exactly `role` (and Frappe's automatic All / Desk User). Returns its email."""
	email = f"rt.{frappe.generate_hash(length=8)}@role-test.example"
	values = {
		"doctype": "User", "email": email, "first_name": "RoleTest", "send_welcome_email": 0,
		"user_type": "Website User" if role in WEBSITE_ROLES else "System User", "roles": [{"role": role}],
	}
	if role == "Estate Auditor":
		values["auditor_expires_on"] = add_days(nowdate(), 30)
	values.update(extra)
	doc = frappe.get_doc(values)
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc.name


@contextmanager
def as_user(user: str):
	frappe.set_user(user)
	try:
		yield
	finally:
		frappe.set_user("Administrator")
