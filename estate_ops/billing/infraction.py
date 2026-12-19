"""Fines (spec §8): free-form. An Infraction records what happened on a unit and a fine amount
entered by the office. An Estate Administrator *declares* it, which raises a Sales Invoice with the
Fine item (the line description is what happened) billed to the responsible Customer.
Fines are ordinary estate charges (charge_kind "Fine"), so they count towards the 3-month
suspension rule. Before it is declared the office can edit or withdraw it; afterwards only a
credit note, with a reason, by an Estate Administrator, undoes it. The self-dealing guards (spec §7a)
apply to every step."""

import frappe
from frappe.utils import add_days, getdate, now_datetime, today

from estate_ops.billing.monthly import make_invoice
from estate_ops.portal import self_dealing
from estate_ops.utils import billing

APPROVERS = {"Estate Administrator", "System Manager"}
OFFICE = APPROVERS | {"Estate Office"}
FINE_ITEM = "Fine"


def unit_customers(unit: str) -> dict:
	"""{customer: 'Occupant' | 'Owner'} for the people who may be held responsible on this unit."""
	today_ = today()
	rows = frappe.db.sql(
		"""select customer from `tabUnit Occupant` where parent = %s and (active_to is null or active_to >= %s)""", (unit, today_)
	)
	found = {r[0]: "Occupant" for r in rows if r[0]}
	facts = frappe.db.get_value("Unit", unit, ["occupant"], as_dict=True) or {}
	if facts.get("occupant"):
		found[facts["occupant"]] = "Occupant"
	owner = billing.owner_customer(unit)
	from estate_ops.utils.ownership import effective_owner

	for customer in (effective_owner(unit)[0], owner):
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


def _declarer_only(what):
	if not APPROVERS & set(frappe.get_roles()):
		frappe.throw(f"Only an Estate Administrator can {what}.", frappe.PermissionError)


def _office_only():
	if not OFFICE & set(frappe.get_roles()):
		frappe.throw("Only the estate office can withdraw a fine.", frappe.PermissionError)


def _fine(name, status, verb):
	doc = frappe.get_doc("Infraction", name)
	if doc.status != status:
		frappe.throw(f"This fine is {doc.status.lower()}; it cannot be {verb}.")
	return doc


@frappe.whitelist()
def declare(name: str) -> str:
	"""Estate Administrator declares the fine: raises the Sales Invoice (Fine item, what happened as the line)."""
	_declarer_only("declare a fine")
	doc = _fine(name, "Proposed", "declared")
	guard("Declare fine", doc)
	if not billing.is_billable(doc.responsible_customer):
		frappe.throw("This resident has moved out and cannot be billed. Collect it manually and withdraw the fine.")
	unit = frappe.get_doc("Unit", doc.unit)
	posting = getdate(today())
	due = getdate(doc.due_date) if doc.due_date else add_days(posting, 30)
	invoice = make_invoice(
		doc.company, unit, doc.responsible_customer, "Fine",
		[{"item": FINE_ITEM, "amount": doc.amount, "description": doc.details}], posting, due,
	)
	frappe.db.set_value("Sales Invoice", invoice.name, "infraction", doc.name)
	doc.db_set({"status": "Declared", "declared_by": frappe.session.user, "declared_on": now_datetime(), "invoice": invoice.name, "due_date": due})
	return invoice.name


@frappe.whitelist()
def withdraw(name: str, reason: str = "") -> None:
	"""The office withdraws a fine that has not been declared. Nothing is billed."""
	_office_only()
	doc = _fine(name, "Proposed", "withdrawn")
	guard("Withdraw fine", doc)
	doc.db_set({"status": "Withdrawn", "withdrawal_reason": (reason or "").strip() or None})


@frappe.whitelist()
def reverse(name: str, reason: str) -> str:
	"""Estate Administrator reverses a declared fine with a credit note against its invoice. Reason required."""
	_declarer_only("reverse a fine")
	doc = _fine(name, "Declared", "reversed")
	if not (reason or "").strip():
		frappe.throw("Give a reason for reversing the fine.")
	guard("Reverse fine", doc)
	from erpnext.controllers.sales_and_purchase_return import make_return_doc

	user = frappe.session.user
	frappe.set_user("Administrator")  # as make_invoice: the caller's permission was checked above
	try:
		credit_note = make_return_doc("Sales Invoice", doc.invoice)
		credit_note.infraction = None
		credit_note.update_outstanding_for_self = 0  # settle the fine invoice itself, not leave a floating credit
		credit_note.remarks = f"Fine {doc.name} reversed: {reason.strip()}"
		credit_note.flags.ignore_permissions = True
		credit_note.insert()
		credit_note.submit()
	finally:
		frappe.set_user(user)
	doc.db_set({"status": "Reversed", "reversed_by": user, "reversed_on": now_datetime(), "reversal_reason": reason.strip(), "credit_note": credit_note.name})
	return credit_note.name
