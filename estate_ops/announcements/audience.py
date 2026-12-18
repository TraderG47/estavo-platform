"""Who an announcement goes to (spec addendum §1): everyone matching any Include row, minus everyone matching any Exclude row,
one person once (by Contact and by phone number), former residents never."""

import frappe
from frappe.utils import today

from estate_ops.utils import ownership
from estate_ops.utils.address import unit_address
from estate_ops.whatsapp import optin
from estate_ops.whatsapp.contacts import normalize_phone

COMMUNITY_BLOCK = "Willcrown Estate Community"
STAFF_ROLES = ("Estate Administrator", "Estate President", "Estate Office", "Finance Office")
LEADS = ("Primary Resident", "Deputy")
OCCUPANT, OWNER, GUARD, STAFF = "occupant", "owner", "guard", "staff"


def _entry(kind, *, contact=None, guard=None, user=None, unit=None, role="", verified=False) -> dict:
	return {"kind": kind, "contact": contact, "guard": guard, "user": user, "unit": unit, "role": role, "verified": bool(verified)}


def _units(company, **filters) -> list:
	return frappe.get_all("Unit", filters={"company": company, **filters}, pluck="name")


def _occupants(units, roles=None) -> list:
	if not units:
		return []
	rows = frappe.db.sql(
		"""select parent, contact, role, whatsapp_verified from `tabUnit Occupant` where parenttype = 'Unit' and parent in %(units)s
		and ifnull(contact, '') != '' and (active_from is null or active_from <= %(today)s) and (active_to is null or active_to >= %(today)s)""",
		{"units": tuple(units), "today": today()}, as_dict=True,
	)
	return [_entry(OCCUPANT, contact=r.contact, unit=r.parent, role=r.role, verified=r.whatsapp_verified) for r in rows if not roles or r.role in roles]


def _owners(units) -> list:
	found = []
	for unit in units:
		contact = ownership.effective_owner(unit)[1]
		if contact:
			found.append(_entry(OWNER, contact=contact, unit=unit, role="Owner"))
	return found


def _guards(company) -> list:
	return [_entry(GUARD, guard=g, role="Gate guard") for g in frappe.get_all("Gate Guard", filters={"company": company, "status": "Active"}, pluck="name")]


def _staff() -> list:
	users = frappe.db.sql(
		"""select distinct u.name from `tabUser` u join `tabHas Role` r on r.parent = u.name and r.parenttype = 'User'
		where u.enabled = 1 and u.user_type = 'System User' and r.role in %s and u.name not in ('Administrator', 'Guest')""", (STAFF_ROLES,))
	return [_entry(STAFF, user=u[0], role="Staff") for u in users]


def _tagged(company, tag) -> list:
	if not tag:
		return []
	found = []
	for parent, parenttype in frappe.db.sql("select parent, parenttype from `tabEstate Contact Tag` where tag = %s", tag):
		if parenttype == "Contact":
			units = frappe.db.sql("select parent from `tabUnit Occupant` where parenttype = 'Unit' and contact = %s limit 1", parent)
			# an occupant needs a verified number; a tagged landlord or other person only needs one on record
			occupant = _occupants([units[0][0]]) if units else []
			mine = [e for e in occupant if e["contact"] == parent]
			found.append(mine[0] if mine else _entry(OWNER, contact=parent, role="Tagged"))
		elif parenttype == "Gate Guard" and frappe.db.get_value("Gate Guard", parent, "status") == "Active":
			found.append(_entry(GUARD, guard=parent, role="Gate guard"))
	return found


def _person(contact) -> list:
	if not contact:
		return []
	units = frappe.db.sql("select parent from `tabUnit Occupant` where parenttype = 'Unit' and contact = %s", contact)
	mine = [e for e in _occupants([u[0] for u in units]) if e["contact"] == contact]
	return mine[:1] or [_entry(OWNER, contact=contact, role="Person")]


def members(company: str, row) -> list:
	group, people = row.audience_group, row.get("people") or "Both"

	def of(units):
		return (_occupants(units) if people in ("Occupants", "Both") else []) + (_owners(units) if people in ("Owners", "Both") else [])

	if group == "All occupants":
		return _occupants(_units(company))
	if group == "Household leads":
		return _occupants(_units(company), LEADS)
	if group == "Landlords / owners":
		return _owners(_units(company))
	if group in ("Block", "Willcrown Estate Community"):
		block = row.block if group == "Block" else COMMUNITY_BLOCK
		buildings = frappe.get_all("Building", filters={"company": company, "block": block}, pluck="name") if block else []
		units = _units(company, building=["in", buildings]) if buildings else []
		return of(units) if group == "Block" else _occupants(units)
	if group == "Building":
		return of(_units(company, building=row.building)) if row.building else []
	if group == "Unit":
		return of([row.unit]) if row.unit and frappe.db.get_value("Unit", row.unit, "company") == company else []
	if group == "Short-let units":
		units = _units(company, is_short_let=1)
		operators = [_entry(OWNER, contact=c, unit=u, role="Short-let operator")
			for u, c in frappe.db.sql("select name, short_let_contact from `tabUnit` where name in %s and ifnull(short_let_contact, '') != ''", (tuple(units) or ("",),))]
		return _owners(units) + operators
	if group == "Gate guards":
		return _guards(company)
	if group == "Staff":
		return _staff()
	if group == "Tag":
		return _tagged(company, row.tag)
	if group == "Person":
		return _person(row.contact)
	return []


def _details(entry) -> dict:
	"""Adds the name, phone and email."""
	if entry["contact"]:
		row = frappe.db.get_value("Contact", entry["contact"], ["first_name", "last_name", "mobile_no", "email_id", "estate_resident_status"], as_dict=True)
		if not row:
			return {}
		entry.update(name=" ".join(x for x in (row.first_name, row.last_name) if x), phone=row.mobile_no or "", email=row.email_id or "",
			former=row.estate_resident_status == "Former Resident")
	elif entry["guard"]:
		row = frappe.db.get_value("Gate Guard", entry["guard"], ["full_name", "whatsapp_number", "user"], as_dict=True)
		entry.update(name=row.full_name, phone=row.whatsapp_number or "", email="", former=False)
	else:
		row = frappe.db.get_value("User", entry["user"], ["full_name", "mobile_no", "email"], as_dict=True)
		entry.update(name=row.full_name, phone=row.mobile_no or "", email=row.email or "", former=False)
	return entry


def reachability(entry) -> str:
	if not normalize_phone(entry["phone"]):
		return "Not reachable: no number"
	if entry["kind"] == OCCUPANT and not entry["verified"]:
		return "Not reachable: unverified"
	if not optin.may_send(entry["phone"]):
		return "Not reachable: not opted in"
	return "Yes"


def _keys(entry) -> set:
	keys = {("contact", entry["contact"])} if entry["contact"] else set()
	if entry["guard"]:
		keys.add(("guard", entry["guard"]))
	if entry["user"]:
		keys.add(("user", entry["user"]))
	phone = normalize_phone(entry["phone"])
	if phone:
		keys.add(("phone", phone))
	return keys


def resolve(notice) -> list:
	"""The people this notice would go to now, one row each: name, unit, role, phone, email, reachable."""
	included, excluded = [], set()
	for row in notice.audience:
		entries = [e for e in (_details(x) for x in members(notice.company, row)) if e and not e["former"]]
		if row.mode == "Exclude":
			for e in entries:
				excluded |= _keys(e)
		else:
			included += entries
	# a person who matches twice keeps the way in that needs least (an owner or staff member needs no verification)
	included.sort(key=lambda e: e["kind"] == OCCUPANT and not e["verified"])
	seen, out = set(), []
	for entry in included:
		keys = _keys(entry)
		if keys & excluded or keys & seen:
			seen |= keys
			continue
		seen |= keys
		entry["reachable"] = reachability(entry)
		entry["address"] = unit_address(entry["unit"]) if entry["unit"] else ""
		out.append(entry)
	return sorted(out, key=lambda e: (e["name"] or "").lower())
