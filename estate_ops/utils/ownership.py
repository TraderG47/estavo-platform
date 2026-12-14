"""Who owns a unit (decision 43): the Building as a whole, or each Unit, never both. Every check that asks "who owns
this unit" asks here.

A unit's own owner counts first (only old data can have one under a building owner). The Building's owner counts only
while no unit in the building records an owner of its own; otherwise a unit without one has no billable owner."""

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


# --- refusals (Building.validate and Unit.validate, so the desk and Data Import alike) --------------------------------

def _changed(doc, fields) -> bool:
	before = doc.get_doc_before_save()
	return not before or any((before.get(f) or None) != (doc.get(f) or None) for f in fields)


def check_building(doc):
	"""Only a change of the owner (or of the building type) is checked: an old conflict does not block other saves."""
	if not any(doc.get(f) for f in BUILDING_FIELDS) or not _changed(doc, (*BUILDING_FIELDS, "building_type")):
		return
	taken = units_with_owner(doc.name)
	if taken:
		frappe.throw(_("{0} cannot have a building owner: its units are owned individually ({1}).").format(doc.name, ", ".join(taken[:6])))
	if doc.building_type in SINGLE_UNIT_TYPES or frappe.db.count("Unit", {"building": doc.name}) == 1:
		frappe.throw(_("{0} is a single-unit building: record the owner on the unit, not on the building.").format(doc.name))


def check_unit(doc):
	if not (doc.get("owner_customer") or doc.get("owner_contact")) or not _changed(doc, (*UNIT_FIELDS, "building")):
		return
	if building_has_owner(doc.building):
		frappe.throw(_("{0} is owned as a whole, so this unit cannot have its own owner. Use Convert to unit ownership on the building first.").format(doc.building))


# --- conversion -------------------------------------------------------------------------------------------------------

def to_units(building: str, reason: str) -> list:
	"""Write the building owner on every unit that has none of its own, clear the building, and log it. Nobody's
	effective ownership changes. Returns the units written."""
	row = frappe.db.get_value("Building", building, ["company", *UNIT_FIELDS], as_dict=True)
	if not row or not (row.owner_customer or row.owner_contact):
		frappe.throw(_("{0} has no building owner to convert.").format(building))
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
