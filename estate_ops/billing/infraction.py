"""Fines (spec §8): an Infraction is proposed by staff and approved by an Estate Manager;
approval raises a Sales Invoice with the Fine item, billed to the responsible Customer.
Fines are ordinary estate charges (charge_kind "Fine"), so they count towards the
3-month suspension rule. The self-dealing guards (spec §7a) apply to every step."""

import frappe
from frappe.utils import add_days, getdate, now_datetime, today

from estate_ops.billing.monthly import make_invoice
from estate_ops.portal import self_dealing
from estate_ops.utils import billing

APPROVERS = {"Estate Manager", "System Manager"}
FINE_ITEM = "Fine"


def unit_customers(unit: str) -> dict:
	"""{customer: 'Occupant' | 'Owner'} for the people who may be held responsible on this unit."""
	today_ = today()
	rows = frappe.db.sql(
		"""select customer from `tabUnit Occupant` where parent = %s and (active_to is null or active_to >= %s)""", (unit, today_)
	)
	found = {r[0]: "Occupant" for r in rows if r[0]}
	facts = frappe.db.get_value("Unit", unit, ["occupant", "owner_customer"], as_dict=True) or {}
	if facts.get("occupant"):
		found[facts["occupant"]] = "Occupant"
	owner = billing.owner_customer(unit)
	for customer in (facts.get("owner_customer"), owner):
		if customer:
			found.setdefault(customer, "Owner")
	return found


def role_of(unit: str, customer: str) -> str:
	found = unit_customers(unit)
	if customer not in found:
		frappe.throw(f"{customer} is not an occupant or the owner of this unit.")
	return found[customer]


@frappe.whitelist()
def responsible_query(doctype, txt, searchfield, start, page_len, filters):
	unit = (filters or {}).get("unit")
	names = list(unit_customers(unit)) if unit else []
	return [[n, frappe.db.get_value("Customer", n, "customer_name")] for n in names if txt.lower() in n.lower()]


def guard(action, doc):
	customers = set(unit_customers(doc.unit)) | {doc.responsible_customer}
	self_dealing.check(action, customers, doc.doctype, doc.name or "")


def _approver_only():
	if not APPROVERS & set(frappe.get_roles()):
		frappe.throw("Only an Estate Manager can approve or reject a fine.", frappe.PermissionError)


@frappe.whitelist()
def approve(name: str) -> str:
	_approver_only()
	doc = frappe.get_doc("Infraction", name)
	if doc.status != "Proposed":
		frappe.throw(f"This fine is already {doc.status.lower()}.")
	guard("Approve fine", doc)
	if not billing.is_billable(doc.responsible_customer):
		frappe.throw("This resident has moved out and cannot be billed. Collect it manually and reject the fine.")
	unit = frappe.get_doc("Unit", doc.unit)
	posting = getdate(today())
	due = getdate(doc.due_date) if doc.due_date else add_days(posting, 30)
	invoice = make_invoice(doc.company, unit, doc.responsible_customer, "Fine", [{"item": FINE_ITEM, "amount": doc.amount}], posting, due, label=doc.offence_type)
	frappe.db.set_value("Sales Invoice", invoice.name, "infraction", doc.name)
	doc.db_set({"status": "Approved", "approved_by": frappe.session.user, "approved_on": now_datetime(), "invoice": invoice.name, "due_date": due})
	return invoice.name


@frappe.whitelist()
def reject(name: str, reason: str) -> None:
	_approver_only()
	doc = frappe.get_doc("Infraction", name)
	if doc.status != "Proposed":
		frappe.throw(f"This fine is already {doc.status.lower()}.")
	if not (reason or "").strip():
		frappe.throw("Give a reason for rejecting the fine.")
	guard("Reject fine", doc)
	doc.db_set({"status": "Rejected", "approved_by": frappe.session.user, "approved_on": now_datetime(), "rejection_reason": reason})
