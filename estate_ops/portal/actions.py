"""Form posts and downloads behind the resident pages. Each is the same rule set as the
WhatsApp command of the same name (access/household.py), never a second copy."""

import frappe
from frappe import _

from estate_ops.access import deputy, household, service
from estate_ops.portal import issues as issues_mod
from estate_ops.portal.context import get_portal_customer


def who(contact):
	return deputy.actor_label(contact, "portal")


def create_code(contact, customer, form):
	"""Standard (or Special, if the person may) code from the Access Codes form. Returns (code, None) or (None, message)."""
	kind = form.get("code_type") or "Standard"
	visitor = form.get("visitor")
	if kind == "Special":
		if not str(form.get("uses") or "").isdigit() or not str(form.get("days") or "").isdigit():
			return None, "Please give the number of uses and the number of days."
		return household.make_special_code(contact, customer, visitor, int(form["uses"]), int(form["days"]) * 1440)
	minutes = int(form.get("minutes")) if str(form.get("minutes") or "").isdigit() else None
	return household.make_standard_code(contact, customer, visitor, minutes)


def cancel_code(contact, customer, name):
	occ = service.get_occupancy(contact, customer)
	if not service.is_key(occ):
		frappe.throw(_("Only the primary resident or the deputy can cancel household codes."), frappe.PermissionError)
	return service.cancel_code_for_household(name, occ.unit, who(contact))


def appoint_deputy(contact, customer, row_name):
	occ = service.get_occupancy(contact, customer)
	if not (occ and occ.is_primary):
		frappe.throw(_("Only the primary resident can appoint or remove a deputy."), frappe.PermissionError)
	return deputy.appoint_deputy(occ.unit, row_name, who(contact))


def remove_deputy(contact, customer):
	occ = service.get_occupancy(contact, customer)
	if not (occ and occ.is_primary):
		frappe.throw(_("Only the primary resident can appoint or remove a deputy."), frappe.PermissionError)
	return deputy.remove_deputy(occ.unit, who(contact))


@frappe.whitelist()
def codes_report_pdf(weeks=4):
	"""Download report (PDF): the same PDF as WhatsApp CODES REPORT."""
	contact, customer = get_portal_customer()
	result, message = household.codes_report(contact, customer, max(1, min(4, int(weeks))))
	if message:
		frappe.throw(message)
	_kind, pdf, filename, _caption = result
	frappe.local.response.filename = filename
	frappe.local.response.filecontent = pdf
	frappe.local.response.type = "download"


@frappe.whitelist()
def issue_file(file):
	"""A photo on one of this household's Issues (or on a comment of one)."""
	contact, customer = get_portal_customer()
	row = frappe.db.get_value("File", file, ["attached_to_doctype", "attached_to_name", "file_name", "name"], as_dict=True)
	if not row:
		frappe.throw(_("Not found"), frappe.DoesNotExistError)
	issue = row.attached_to_name
	if row.attached_to_doctype == "Communication":
		issue = frappe.db.get_value("Communication", issue, "reference_name")
	elif row.attached_to_doctype != "Issue":
		frappe.throw(_("You don't have access to this record."), frappe.PermissionError)
	issues_mod.own_issue(issue, customer)
	doc = frappe.get_doc("File", file)
	frappe.local.response.filename = doc.file_name
	with open(doc.get_full_path(), "rb") as f:
		frappe.local.response.filecontent = f.read()
	frappe.local.response.type = "download"
