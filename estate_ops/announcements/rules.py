"""Who may do what with a notice (spec addendum §6)."""

import frappe
from frappe.utils import cint

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

APPROVERS = {"Estate Administrator", "System Manager"}
OFFICE = "Estate Office"


def roles() -> set:
	return set(frappe.get_roles())


def is_approver() -> bool:
	return bool(roles() & APPROVERS)


def is_staff_writer() -> bool:
	return bool(roles() & (APPROVERS | {OFFICE}))


def needs_approval(company) -> bool:
	return bool(cint(get_setting(company, "announcement_requires_approval")))


def require_writer():
	if not is_staff_writer():
		frappe.throw("Only the Estate Office, Estate Administrator, Estate President or System Manager can do this.", frappe.PermissionError)


def require_approver():
	if not is_approver():
		frappe.throw("Only the Estate Administrator, Estate President or System Manager can do this.", frappe.PermissionError)


def require_control(doc):
	"""Cancel, withdraw, remind: approvers; also the Estate Office for its own while approval is off."""
	if is_approver():
		return
	if OFFICE in roles() and doc.owner == frappe.session.user and not needs_approval(doc.company):
		return
	frappe.throw("Only the Estate Administrator, Estate President or System Manager can do this.", frappe.PermissionError)
