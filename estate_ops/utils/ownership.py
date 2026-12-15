"""Who owns a unit (decision 43). Every check that asks "who owns this unit" asks here.

- Single-unit building (Standalone, Undeveloped plot): the owner is recorded on the Building, never on the unit.
- Multi-unit building with an owner: that owner has every unit; no unit has its own.
- Multi-unit building without one: each unit may have its own owner.
- "Occupant services only" (decision 45): none of the above. An owner is optional, recorded on a unit only.

A unit's own owner counts first (only old data can have one where the rule forbids it). The Building's owner counts
only while no unit in the building records an owner of its own; otherwise a unit without one has no billable owner."""

import frappe
from frappe import _

UNIT_FIELDS = ("owner_customer", "owner_contact")
BUILDING_FIELDS = (*UNIT_FIELDS, "owner_first_name", "owner_last_name", "owner_whatsapp")
SINGLE_UNIT_TYPES = ("Standalone", "Undeveloped plot")

_OWN = "(ifnull({0}.owner_customer, '') != '' or ifnull({0}.owner_contact, '') != '')"


def _effective(field: str) -> str:
	return f"""case when {_OWN.format('u')} then nullif(u.{field}, '')
		when not exists (select 1 from `tabUnit` o where o.building = u.building and {_OWN.format('o')}) then nullif(b.{field}, '')
	end"""


_OWNED = f"""select u.name as unit, u.company, u.building, {_effective('owner_customer')} as customer, {_effective('owner_contact')} as contact
	from `tabUnit` u left join `tabBuilding` b on b.name = u.building"""


def effective_owner(unit: str) -> tuple:
	"""(owner customer, owner contact) of a unit, either of which may be None."""
	rows = frappe.db.sql(_OWNED + " where u.name = %s", unit, as_dict=True)
	return (rows[0].customer, rows[0].contact) if rows else (None, None)


def effective_of(doc) -> tuple:
	"""effective_owner() of a Unit document as it stands, saved or not."""
	if doc.get("owner_customer") or doc.get("owner_contact"):
		return doc.get("owner_customer") or None, doc.get("owner_contact") or None
	if not doc.get("building") or units_with_owner(doc.building, apart_from=doc.name):
		return None, None
	row = frappe.db.get_value("Building", doc.building, list(UNIT_FIELDS), as_dict=True)
	return (row.owner_customer or None, row.owner_contact or None) if row else (None, None)


def owned(customer: str | None = None, contact: str | None = None) -> list:
	"""[{unit, company, building, customer, contact}] of every unit with an owner, or of this owner."""
	if customer is None and contact is None:
		return frappe.db.sql(f"select * from ({_OWNED}) x where customer is not null or contact is not null order by unit", as_dict=True)
	column, result, value = ("owner_customer", "customer", customer) if customer is not None else ("owner_contact", "contact", contact)
	if not value:
		return []
	# Narrow by index first (the units naming this owner, and the units of buildings that do), then apply the rule.
	names = frappe.db.sql_list(
		f"""select name from `tabUnit` where {column} = %(v)s
		union select u.name from `tabBuilding` b join `tabUnit` u on u.building = b.name where b.{column} = %(v)s""",
		{"v": value},
	)
	if not names:
		return []
	return frappe.db.sql(f"select * from ({_OWNED} where u.name in %(names)s) x where {result} = %(v)s order by unit",
		{"names": tuple(names), "v": value}, as_dict=True)


def units_owned(customer: str) -> list:
	return [r.unit for r in owned(customer=customer or "")]


def units_with_owner(building: str, apart_from: str | None = None) -> list:
	"""The units of this building that record an owner of their own."""
	return frappe.db.sql_list(
		f"select name from `tabUnit` u where u.building = %s and u.name != %s and {_OWN.format('u')} order by name",
		(building, apart_from or ""),
	)


def building_has_owner(building: str | None) -> bool:
	if not building:
		return False
	row = frappe.db.get_value("Building", building, list(UNIT_FIELDS), as_dict=True)
	return bool(row and (row.owner_customer or row.owner_contact))


def occupant_services_only(building: str | None) -> bool:
	return bool(building and frappe.db.get_value("Building", building, "occupant_services_only"))


def is_single_unit(building: str | None) -> bool:
	"""By building type: it does not change as units are added. Never for an occupant-services-only building."""
	if not building:
		return False
	row = frappe.db.get_value("Building", building, ["building_type", "occupant_services_only"], as_dict=True)
	return bool(row) and row.building_type in SINGLE_UNIT_TYPES and not row.occupant_services_only


# --- refusals (Building.validate and Unit.validate, so the desk and Data Import alike) --------------------------------

def _changed(doc, fields) -> bool:
	before = doc.get_doc_before_save()
	return not before or any((before.get(f) or None) != (doc.get(f) or None) for f in fields)


def check_building(doc):
	"""Only a change of the owner (or of the building type or flag) is checked: an old conflict does not block other saves."""
	if not any(doc.get(f) for f in BUILDING_FIELDS) or not _changed(doc, (*BUILDING_FIELDS, "building_type", "occupant_services_only")):
		return
	if doc.get("occupant_services_only"):
		frappe.throw(_("{0} is for occupant services only: record any owner on the unit, not on the building.").format(doc.name))
	taken = units_with_owner(doc.name)
	if not taken:
		return
	if doc.building_type in SINGLE_UNIT_TYPES:
		frappe.throw(_("{0} still has the owner recorded on its unit ({1}). Move it to the building first.").format(doc.name, taken[0]))
	frappe.throw(_("{0} cannot have a building owner: its units are owned individually ({1}).").format(doc.name, ", ".join(taken[:6])))


def check_unit(doc):
	if not (doc.get("owner_customer") or doc.get("owner_contact")) or not _changed(doc, (*UNIT_FIELDS, "building")):
		return
	if is_single_unit(doc.building):
		frappe.throw(_("{0} is a single-unit building: record the owner on the building, not on the unit.").format(doc.building))
	if building_has_owner(doc.building):
		frappe.throw(_("{0} is owned as a whole, so this unit cannot have its own owner. Use Convert to unit ownership on the building first.").format(doc.building))


def log_change(doctype: str, name: str, company: str, old: str | None, new: str | None):
	"""Who changed an owner, when, from whom to whom: a comment on the record and a Staff Action Log row."""
	detail = f"Owner changed from {old or 'none'} to {new or 'none'}."
	frappe.get_doc(doctype, name).add_comment("Info", detail)
	frappe.get_doc({"doctype": "Staff Action Log", "acted_by": frappe.session.user, "outcome": "Owner changed", "company": company,
		"action": "Change of owner", "customer": new, "reference_doctype": doctype, "reference_name": name,
		"detail": detail}).insert(ignore_permissions=True)


def set_building_owner(building: str, customer: str | None, contact: str | None):
	"""Write a single-unit building's owner directly (an approved change of ownership)."""
	frappe.db.set_value("Building", building, {**dict.fromkeys(BUILDING_FIELDS), "owner_customer": customer, "owner_contact": contact})


def to_building(building: str, reason: str) -> list:
	"""Units record an owner who owns the building (a single-unit building, or one person owning every flat): move the
	owner to the building and clear the units. Nobody's effective ownership changes. Used on data entered before this
	rule. Returns the units cleared."""
	if occupant_services_only(building):
		frappe.throw(_("{0} is for occupant services only: owners stay on the units.").format(building))
	row = frappe.db.get_value("Building", building, ["company", *UNIT_FIELDS], as_dict=True)
	units = units_with_owner(building)
	if not units:
		frappe.throw(_("{0}: no unit records an owner.").format(building))
	if len(units) != frappe.db.count("Unit", {"building": building}) and not (row.owner_customer or row.owner_contact):
		frappe.throw(_("{0}: not every unit records an owner, so it cannot be taken as one owner's.").format(building))
	recorded = [frappe.db.get_value("Unit", u, list(UNIT_FIELDS), as_dict=True) for u in units]
	owner = {}
	for field in UNIT_FIELDS:
		values = {r[field] for r in [row, *recorded] if r[field]}
		if len(values) > 1:
			frappe.throw(_("{0} and its units record different owners ({1}).").format(building, ", ".join(sorted(values))))
		owner[field] = values.pop() if values else None
	set_building_owner(building, owner["owner_customer"], owner["owner_contact"])
	for unit in units:
		frappe.db.set_value("Unit", unit, dict.fromkeys(UNIT_FIELDS))
	detail = f"Owner {owner['owner_customer'] or owner['owner_contact']} moved from {len(units)} unit(s) to the building. Reason: {reason}"
	frappe.get_doc("Building", building).add_comment("Info", detail)
	frappe.get_doc({"doctype": "Staff Action Log", "acted_by": frappe.session.user, "outcome": "Owner changed", "company": row.company,
		"action": "Move owner to the building", "customer": owner["owner_customer"], "reference_doctype": "Building",
		"reference_name": building, "detail": detail}).insert(ignore_permissions=True)
	return units


# --- conversion -------------------------------------------------------------------------------------------------------

def to_units(building: str, reason: str) -> list:
	"""Write the building owner on every unit that has none of its own, clear the building, and log it. Nobody's
	effective ownership changes. Returns the units written."""
	row = frappe.db.get_value("Building", building, ["company", *UNIT_FIELDS], as_dict=True)
	if not row or not (row.owner_customer or row.owner_contact):
		frappe.throw(_("{0} has no building owner to convert.").format(building))
	if is_single_unit(building):
		frappe.throw(_("{0} is a single-unit building: its owner stays on the building.").format(building))
	written = []
	for unit in frappe.get_all("Unit", filters={"building": building}, fields=["name", *UNIT_FIELDS], order_by="name"):
		if unit.owner_customer or unit.owner_contact:
			continue
		frappe.db.set_value("Unit", unit.name, {"owner_customer": row.owner_customer, "owner_contact": row.owner_contact})
		written.append(unit.name)
	frappe.db.set_value("Building", building, dict.fromkeys(BUILDING_FIELDS))
	detail = f"Converted to unit ownership. Owner {row.owner_customer or row.owner_contact} written on {len(written)} unit(s). Reason: {reason}"
	frappe.get_doc("Building", building).add_comment("Info", detail)
	frappe.get_doc({"doctype": "Staff Action Log", "acted_by": frappe.session.user, "outcome": "Owner changed", "company": row.company,
		"action": "Convert to unit ownership", "customer": row.owner_customer, "reference_doctype": "Building",
		"reference_name": building, "detail": detail}).insert(ignore_permissions=True)
	return written


@frappe.whitelist(methods=["POST"])
def convert_to_unit_ownership(building: str, reason: str):
	from estate_ops.portal import self_dealing
	from estate_ops.portal.ownership import _require_manager

	_require_manager()
	frappe.get_doc("Building", building).check_permission("write")
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Give the reason for the change."))
	self_dealing.check("Convert to unit ownership", [frappe.db.get_value("Building", building, "owner_customer")], "Building", building)
	return to_units(building, reason)
