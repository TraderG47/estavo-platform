"""Change of ownership (move-in/out addendum §6): the Estate Manager allows it for a unit, the former owner submits the
new owner(s) on their portal, the Estate Manager approves once the former owner's bills for the unit are settled."""

import frappe
from frappe import _
from frappe.utils import add_days, cint, format_date, getdate, now_datetime, today, validate_email_address

from estate_ops.billing import transfers
from estate_ops.portal import landlord, self_dealing
from estate_ops.utils import lifecycle
from estate_ops.utils.address import unit_address
from estate_ops.utils.money import naira
from estate_ops.whatsapp.contacts import active_contact_for_phone

SWITCH = "enable_ownership_change"
MANAGERS = {"Estate Manager", "Estate President", "System Manager"}
SUBMITTED, APPROVED, REJECTED = "Submitted", "Approved", "Rejected"
MAX_OWNERS = 3


def _require_manager():
	if not MANAGERS & set(frappe.get_roles()):
		frappe.throw(_("Change of ownership is an Estate Manager action."), frappe.PermissionError)


@frappe.whitelist()
def allow(unit_name: str):
	_require_manager()
	company = frappe.db.get_value("Unit", unit_name, "company")
	lifecycle.require(company, SWITCH)
	customer, contact = landlord.effective_owner(unit_name)
	if not customer or not contact:
		frappe.throw(_("Record the unit's owner and their contact first."))
	self_dealing.check("Allow change of ownership", [customer, frappe.db.get_value("Unit", unit_name, "occupant")], "Unit", unit_name)
	until = add_days(today(), lifecycle.value(company, "ownership_change_window_days"))
	frappe.db.set_value("Unit", unit_name, {"ownership_change_allowed_until": until,
		"ownership_change_allowed_by": frappe.session.user, "ownership_change_allowed_on": now_datetime()})
	frappe.get_doc("Unit", unit_name).add_comment("Info", f"Change of ownership allowed until {until}.")
	frappe.db.commit()
	return str(until)


def _withdraw(unit_name):
	frappe.db.set_value("Unit", unit_name, {"ownership_change_allowed_until": None, "ownership_change_allowed_by": None,
		"ownership_change_allowed_on": None})


def switched_off(company: str):
	"""Open permissions are withdrawn; requests already submitted can still be decided."""
	for name in frappe.get_all("Unit", filters={"company": company, "ownership_change_allowed_until": ["is", "set"]}, pluck="name"):
		_withdraw(name)


def state_for_owner(unit_name: str) -> dict:
	pending = frappe.db.get_value("Ownership Change Request", {"unit": unit_name, "status": SUBMITTED}, "name")
	company, until = frappe.db.get_value("Unit", unit_name, ["company", "ownership_change_allowed_until"])
	allowed = bool(until and getdate(until) >= getdate(today()) and lifecycle.is_enabled(company, SWITCH))
	return {"pending": pending, "allowed": allowed and not pending}


def owners_from_form(form) -> list:
	out = []
	for n in range(1, MAX_OWNERS + 1):
		row = {key: (form.get(f"{key}_{n}") or "").strip() for key in ("first_name", "last_name", "whatsapp", "email")}
		if any(row.values()):
			out.append(row)
	return out


def submit(unit_name: str, effective_date: str, owners: list) -> str:
	"""Portal only: the current owner of this unit."""
	contact, customer = landlord.require_owner_of(unit_name)
	company = frappe.db.get_value("Unit", unit_name, "company")
	lifecycle.require(company, SWITCH)
	frappe.db.sql("select name from tabUnit where name = %s for update", unit_name)
	if not state_for_owner(unit_name)["allowed"]:
		frappe.throw(_("A change of ownership is not open for this unit. Please contact the estate office."))
	if not effective_date:
		frappe.throw(_("Give the effective date of the change."))
	if not owners or len(owners) > MAX_OWNERS:
		frappe.throw(_("Give the new owner's name and WhatsApp number."))
	for row in owners:
		digits = "".join(ch for ch in row.get("whatsapp", "") if ch.isdigit())
		if not row.get("first_name") or not row.get("last_name") or len(digits) < 10:
			frappe.throw(_("Each new owner needs a first name, a last name and a WhatsApp number."))
		if row.get("email"):
			validate_email_address(row["email"], throw=True)
	doc = frappe.get_doc({"doctype": "Ownership Change Request", "company": company, "unit": unit_name,
		"unit_address": unit_address(unit_name), "former_owner": customer, "former_owner_contact": contact,
		"effective_date": getdate(effective_date), "status": SUBMITTED, "submitted_by": frappe.session.user,
		"submitted_on": now_datetime(), "owners": owners}).insert(ignore_permissions=True)
	_withdraw(unit_name)  # used
	address, day = doc.unit_address, format_date(today(), "d MMM yyyy")
	_tell(doc, "ownership_change_submitted", contact, [address, day], "Your change of ownership request was received",
		f"Update from Kingsbay Estate: your change of ownership request for {address} was received on {day}. The estate office "
		"will review it and tell you the outcome.")
	_tell_managers(doc)
	frappe.db.commit()
	return doc.name


def _tell(doc, key, contact, params, subject, text):
	from estate_ops.whatsapp import notify

	if contact:
		notify._enqueue("send_person_notice", key=key, company=doc.company, contact=contact, params=params, subject=subject,
			text=text, reference=(doc.doctype, f"{doc.name}:{key}:{contact}"))


def _tell_managers(doc):
	users = frappe.db.sql(
		"""select distinct u.name from `tabUser` u join `tabHas Role` r on r.parent = u.name and r.parenttype = 'User'
		where u.enabled = 1 and u.user_type = 'System User' and r.role in ('Estate Manager', 'Estate President') and u.name != 'Administrator'
		and ifnull(u.estate_company, '') in ('', %s)""",
		doc.company,
		pluck=True,
	)
	text = f"Change of ownership for {doc.unit_address} is waiting for your decision ({doc.name})."
	for user in users:
		frappe.get_doc({"doctype": "ToDo", "allocated_to": user, "description": text, "reference_type": doc.doctype,
			"reference_name": doc.name}).insert(ignore_permissions=True)
	if users:
		try:
			frappe.sendmail(recipients=users, subject=text, message=f"<p>{frappe.utils.escape_html(text)}</p>",
				reference_doctype=doc.doctype, reference_name=doc.name)
		except Exception:
			frappe.log_error(title="Ownership change email not sent", message=doc.name)


def outstanding_for_unit(customer: str, unit_name: str) -> float:
	invoices = frappe.db.sql(
		"""select sum(outstanding_amount) from `tabSales Invoice` where customer = %s and unit = %s and docstatus = 1
		and is_return = 0""",
		(customer, unit_name),
	)[0][0] or 0
	return float(invoices) + transfers.owed_by_journal(customer, unit=unit_name)


def _open_request(name):
	doc = frappe.get_doc("Ownership Change Request", name, for_update=True)
	if doc.status != SUBMITTED:
		frappe.throw(_("This request has already been decided."))
	return doc


def _close_todos(doc):
	for todo in frappe.get_all("ToDo", filters={"reference_type": doc.doctype, "reference_name": doc.name, "status": "Open"}, pluck="name"):
		frappe.db.set_value("ToDo", todo, "status", "Closed")


@frappe.whitelist()
def reject(name: str, reason: str):
	_require_manager()
	doc = _open_request(name)
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("A reason is required."))
	self_dealing.check("Reject change of ownership", [doc.former_owner], "Unit", doc.unit)
	doc.db_set({"status": REJECTED, "reject_reason": reason, "decided_by": frappe.session.user, "decided_on": now_datetime()})
	_close_todos(doc)
	frappe.db.commit()
	return doc.status


@frappe.whitelist()
def approve(name: str):
	_require_manager()
	doc = _open_request(name)
	unit = frappe.get_doc("Unit", doc.unit, for_update=True)
	self_dealing.check("Approve change of ownership", [doc.former_owner, unit.occupant], "Unit", unit.name)
	if getdate(doc.effective_date) > getdate(today()):
		frappe.throw(_("Approve on or after the effective date, {0}.").format(format_date(doc.effective_date, "d MMM yyyy")))
	if landlord.effective_owner(unit.name)[0] != doc.former_owner:
		frappe.throw(_("The unit's owner has changed since this request was made. Reject it."))
	owed = outstanding_for_unit(doc.former_owner, unit.name)
	if owed > 0:
		frappe.throw(_("Outstanding owner bills of {0} must be settled before the change.").format(naira(owed)))
	customer, contacts = _new_owner(doc.owners)
	if customer == doc.former_owner:
		frappe.throw(_("The new owner is the same account as the former owner."))
	_swap(unit, doc.former_owner, customer, contacts[0], doc)
	doc.db_set({"status": APPROVED, "decided_by": frappe.session.user, "decided_on": now_datetime(), "new_owner": customer})
	unit.add_comment("Info", f"{doc.name}: owner changed from {doc.former_owner} (Former Owner) to {customer}, effective "
		f"{doc.effective_date}.")
	_close_todos(doc)
	_end_former_rights(doc.former_owner_contact)
	_notices(doc, unit.name, customer, contacts)
	frappe.db.commit()
	return customer


def _may_reuse_account(contact: str) -> str | None:
	"""A matched person keeps their own account only if it is theirs: as a Primary Resident or as an owner."""
	customer = frappe.db.get_value("Unit Occupant", {"contact": contact, "parenttype": "Unit", "role": "Primary Resident",
		"active_to": ["is", "not set"]}, "customer")
	return customer or frappe.db.get_value("Unit", {"owner_contact": contact}, "owner_customer") or frappe.db.get_value(
		"Building", {"owner_contact": contact}, "owner_customer")


def _new_owner(rows) -> tuple:
	"""(Customer, [Contact]) for the new owner(s): one Customer, several Contacts, matched by phone."""
	found = [active_contact_for_phone(r.whatsapp) for r in rows]
	customer = next((c for c in (_may_reuse_account(f) for f in found if f) if c), None)
	if not customer:
		customer = frappe.get_doc({"doctype": "Customer", "customer_name": f"{rows[0].first_name} {rows[0].last_name}",
			"customer_type": "Individual"}).insert(ignore_permissions=True).name
	contacts = []
	for row, name in zip(rows, found):
		if name:
			contact = frappe.get_doc("Contact", name)
		else:
			contact = frappe.get_doc({"doctype": "Contact", "first_name": row.first_name, "last_name": row.last_name,
				"phone_nos": [{"phone": row.whatsapp, "is_primary_phone": 1, "is_primary_mobile_no": 1}],
				"email_ids": [{"email_id": row.email, "is_primary": 1}] if row.email else []})
		if not any(l.link_doctype == "Customer" and l.link_name == customer for l in contact.links):
			contact.append("links", {"link_doctype": "Customer", "link_name": customer})
		contact.save(ignore_permissions=True) if name else contact.insert(ignore_permissions=True)
		contacts.append(contact.name)
	return customer, contacts


def _swap(unit, former: str, customer: str, contact: str, request=None):
	building = frappe.get_doc("Building", unit.building)
	others = frappe.get_all("Unit", filters={"building": building.name, "name": ["!=", unit.name]}, pluck="name")
	if building.owner_customer == former:
		# write down every other unit's owner first, so changing the Building shifts nobody else's
		owners = {}
		for name in others:
			owners[name] = landlord.effective_owner(name)
			frappe.db.set_value("Unit", name, {"owner_customer": owners[name][0], "owner_contact": owners[name][1]}, update_modified=False)
		owned = [o[0] for o in owners.values()]
		if all(o == customer for o in owned):  # also true for a building with this one unit
			building.owner_customer, building.owner_contact = customer, contact
		elif former not in owned:
			building.owner_customer = building.owner_contact = None
		if building.owner_customer != former:
			# the bulk-import name and number belong to the former owner
			building.owner_first_name = building.owner_last_name = building.owner_whatsapp = None
			building.save(ignore_permissions=True)
	unit.owner_customer, unit.owner_contact = customer, contact
	if request:
		unit.flags.ownership_change = {"former": former, "date": request.effective_date, "source": "Ownership Change Request",
			"request": request.name}
	if unit.is_short_let:
		from estate_ops.portal import shortlet

		unit.flags.short_let_action = True
		shortlet.clear(unit)
	unit.save(ignore_permissions=True)


def _end_former_rights(contact: str):
	"""With no other unit, the former owner's landlord rights end; their login too, unless they also live here."""
	if not contact or frappe.db.exists("Unit", {"owner_contact": contact}) or frappe.db.exists("Building", {"owner_contact": contact}):
		return
	user = frappe.db.get_value("Contact", contact, "user")
	lives_here = frappe.db.exists("Unit Occupant", {"contact": contact, "parenttype": "Unit", "active_to": ["is", "not set"],
		"role": ["in", ["Primary Resident", "Deputy"]]})
	from estate_ops.portal.website_users import is_staff_user

	if user and not lives_here and not is_staff_user(user):
		frappe.db.set_value("User", user, "enabled", 0)


def _notices(doc, unit_name, customer, contacts):
	address, day = doc.unit_address, format_date(doc.effective_date, "d MMM yyyy")
	for contact in contacts:
		_tell(doc, "new_owner_welcome", contact, [address, day], "Welcome to Kingsbay Estate",
			f"Welcome to Kingsbay Estate. You are now on record as an owner of {address} from {day}. Send LOGIN to this number "
			"to see your account.")
	today_ = format_date(today(), "d MMM yyyy")
	_tell(doc, "ownership_change_approved", doc.former_owner_contact, [address, today_], "Change of ownership approved",
		f"Update from Kingsbay Estate: the change of ownership for {address} was approved on {today_}. The new owner is now on "
		"record for this unit.")
	occupant = frappe.db.get_value("Unit", unit_name, "occupant")
	if occupant and occupant != customer:
		tenant = frappe.db.get_value("Unit Occupant", {"parenttype": "Unit", "parent": unit_name, "is_primary": 1,
			"active_to": ["is", "not set"]}, "contact")
		if tenant and tenant not in contacts:
			_tell(doc, "owner_changed_tenant_notice", tenant, [address], "The owner of your unit has changed",
				f"Update from Kingsbay Estate: the owner of {address} has changed. Your household and your account with the estate "
				"stay as they are.")


def record_direct_change(unit):
	"""Unit.on_update: whenever the owner is changed, record who, when, old and new."""
	before = unit.get_doc_before_save()
	if not before or (before.owner_customer or None) == (unit.owner_customer or None):
		return
	detail = f"Owner changed from {before.owner_customer or 'none'} to {unit.owner_customer or 'none'}."
	unit.add_comment("Info", detail)
	frappe.get_doc({"doctype": "Staff Action Log", "acted_by": frappe.session.user, "outcome": "Owner changed",
		"company": unit.company, "action": "Change of owner", "customer": unit.owner_customer, "reference_doctype": "Unit",
		"reference_name": unit.name, "detail": detail}).insert(ignore_permissions=True)
