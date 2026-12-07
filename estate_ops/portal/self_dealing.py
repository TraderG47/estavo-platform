"""Self-dealing guards (spec §7a): staff must not act on their own household's accounts.

A staff user is *related* to a Customer when their `staff_user` Contact is linked to
that Customer, or is an active Unit Occupant of a unit billed to it (the unit's
occupant or owner Customer). Related staff are refused; everyone else who acts on
such a Customer is logged, and so is every `Administrator` action (exempt from the
refusal). Rows go to the append-only Staff Action Log, shown in the report
"Staff actions on related accounts". Only writes and overrides are logged, not views.
"""

import frappe
from frappe import _
from frappe.utils import today

from estate_ops.payments.service_user import USER as GATEWAY_USER
from estate_ops.utils import system_user

LOG = "Staff Action Log"
EXEMPT = "Administrator"


# --- who is related to whom ---------------------------------------------------

def staff_contacts() -> dict:
	"""{contact: staff_user} for every Contact that has a staff login."""
	return {
		r.name: r.staff_user
		for r in frappe.get_all("Contact", filters={"staff_user": ["is", "set"]}, fields=["name", "staff_user"])
	}


def customers_of_contact(contact: str) -> set:
	customers = set(
		frappe.get_all("Dynamic Link", filters={"parenttype": "Contact", "parent": contact, "link_doctype": "Customer"}, pluck="link_name")
	)
	rows = frappe.db.sql(
		"""select uo.customer, uo.parent unit from `tabUnit Occupant` uo
		where uo.contact = %s and (uo.active_to is null or uo.active_to >= %s)""",
		(contact, today()),
		as_dict=True,
	)
	for row in rows:
		customers.add(row.customer)
		unit = frappe.db.get_value("Unit", row.unit, ["occupant", "owner_customer"], as_dict=True) or {}
		customers.update(c for c in (unit.get("occupant"), unit.get("owner_customer")) if c)
	customers.discard(None)
	return customers


def related_staff(customer: str, contacts: dict = None) -> set:
	"""Staff users related to this Customer."""
	contacts = staff_contacts() if contacts is None else contacts
	return {user for contact, user in contacts.items() if customer in customers_of_contact(contact)}


# --- the check ----------------------------------------------------------------

def refusal_message() -> str:
	managers = frappe.db.sql(
		"""select count(distinct hr.parent) from `tabHas Role` hr join tabUser u on u.name = hr.parent
		where hr.role in ('Estate Manager', 'Estate President') and hr.parenttype = 'User' and u.enabled = 1 and u.user_type = 'System User'"""
	)[0][0]
	other = "Another Estate Manager" if managers > 1 else "A System Manager"
	return _("This action affects your own household. {0} must do it.").format(other)


def check(action: str, customers, reference_doctype: str = "", reference_name: str = "", detail: str = ""):
	"""Refuse (related staff), or log (anyone else acting on a staff member's household)."""
	user = frappe.session.user
	if user in system_user.NOT_STAFF or frappe.flags.in_install or frappe.flags.in_migrate:
		return
	customers = {c for c in (customers or []) if c}
	if not customers:
		return
	contacts = staff_contacts()
	if not contacts:  # nobody on this site is staff-and-resident: nothing to guard
		return
	refused, logs = False, []
	for customer in sorted(customers):
		staff = related_staff(customer, contacts)
		if not staff:
			continue
		if user == EXEMPT:
			outcome = "Done by Administrator"
		elif user == GATEWAY_USER:  # the payment service user is never "related" staff; its actions are logged like anyone's
			outcome = "Done by Payment Gateway"
		elif user in staff:
			outcome, refused = "Refused (own household)", True
		else:
			outcome = "Done by another user"
		logs.append((customer, staff, outcome))
	for customer, staff, outcome in logs:
		_write(user, outcome, action, customer, staff, reference_doctype, reference_name, detail)
	if refused:
		if not frappe.flags.in_test:
			frappe.db.commit()  # keep the refusal entry; the refused action itself never ran
		frappe.throw(refusal_message(), frappe.PermissionError)


def _write(user, outcome, action, customer, staff, reference_doctype, reference_name, detail):
	frappe.get_doc(
		{
			"doctype": LOG, "acted_by": user, "outcome": outcome, "action": action, "customer": customer,
			"related_staff": ", ".join(sorted(staff)), "reference_doctype": reference_doctype,
			"reference_name": reference_name, "detail": (detail or "")[:500],
		}
	).insert(ignore_permissions=True)


# --- doctype hooks ------------------------------------------------------------

def payment_entry(doc, method=None):
	if doc.party_type == "Customer":
		check(f"Payment Entry {method.replace('before_', '')}", [doc.party], doc.doctype, doc.name)


def journal_entry(doc, method=None):
	customers = [row.party for row in doc.get("accounts") or [] if row.party_type == "Customer" and row.party]
	check(f"Journal Entry {method.replace('before_', '')}", customers, doc.doctype, doc.name)


def sales_invoice_submit(doc, method=None):
	"""Credit notes and write-offs only; ordinary invoices (billing runs) are not guarded."""
	if doc.get("is_return"):
		check("Credit note", [doc.customer], doc.doctype, doc.name)
	elif doc.get("write_off_amount"):
		check("Invoice write-off", [doc.customer], doc.doctype, doc.name)


def sales_invoice_cancel(doc, method=None):
	check("Cancel invoice", [doc.customer], doc.doctype, doc.name)


def sales_invoice_amend(doc, method=None):
	if doc.is_new() and doc.get("amended_from"):
		check("Amend invoice", [doc.customer], doc.doctype, doc.name)


def customer_override(doc, method=None):
	if doc.is_new():
		return
	if doc.has_value_changed("estate_status_override"):
		check("Change account status override", [doc.name], doc.doctype, doc.name, detail=str(doc.estate_status_override or ""))


WATCHED_OCCUPANT_FIELDS = ("role", "active_to", "can_generate_codes", "can_generate_special_codes", "authorised_by", "whatsapp_verified")


def unit_occupants(doc, method=None):
	"""Adding, ending or re-authorising occupants, or changing code rights."""
	before = doc.get_doc_before_save()
	previous = {row.name: row for row in before.occupants} if before else {}
	touched, actions = set(), []
	for row in doc.occupants:
		old = previous.get(row.name)
		if old is None:
			touched.add(row.customer)
			actions.append("add occupant")
		elif any((old.get(f) or None) != (row.get(f) or None) for f in WATCHED_OCCUPANT_FIELDS):
			touched.add(row.customer)
			actions.append("change occupant")
	for name, old in previous.items():
		if not any(row.name == name for row in doc.occupants):
			touched.add(old.customer)
			actions.append("remove occupant")
	old_settings = {r.name: r for r in before.charge_settings} if before else {}
	for row in doc.get("charge_settings") or []:
		old = old_settings.get(row.name)
		if old is None or any((old.get(f) or None) != (row.get(f) or None) for f in ("fee", "billed_party", "amount_override", "waive", "active")):
			actions.append("charge setting")
			touched.add(doc.get("occupant"))
	if len(old_settings) != len(doc.get("charge_settings") or []) and before:
		actions.append("charge setting")
		touched.add(doc.get("occupant"))
	if touched:
		touched.update(c for c in (doc.get("occupant"), doc.get("owner_customer")) if c)
		check("Unit occupants: " + ", ".join(sorted(set(actions))), touched, doc.doctype, doc.name)


def staff_issued_code(unit: str):
	"""Desk path `issue_code_as_staff`: staff issuing a code for their own unit."""
	data = frappe.db.get_value("Unit", unit, ["occupant", "owner_customer"], as_dict=True) or {}
	check("Issue access code from desk", [data.get("occupant"), data.get("owner_customer")], "Unit", unit)
