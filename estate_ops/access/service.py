"""Access codes and household authorisation (spec section 4).

Everything WhatsApp commands, the desk and the gate page do with access
codes goes through here, so the rules live in one place:

* Standard code: exactly 1 use; validity is one of the Estate Settings
  presets (default 15 min, 20 min, 1 hr, 6 hr, 1 day; default 1 hr).
* Special code: 1..special_code_max_uses uses, validity up to
  special_code_max_validity_days; only for occupants an Estate Administrator has
  granted can_generate_special_codes (staff may issue them directly).
* A requester needs can_generate_codes AND whatsapp_verified AND an active
  occupancy AND a household that is not SUSPENDED.
"""

import re
import secrets

import frappe

from estate_ops import services
from frappe import _
from frappe.utils import add_to_date, format_datetime, get_datetime, now_datetime, today

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.utils.account_status import get_customer_account_status

STAFF_ROLES = {"Estate Administrator", "Estate Office", "System Manager"}
KEY_ROLES = ("Primary Resident", "Deputy")  # the two who run a household: portal login, billing, Issues, ADD/REMOVE
_DURATION = re.compile(r"^(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)$", re.I)
_UNIT_MINUTES = {"m": 1, "h": 60, "d": 1440}


# -- durations -----------------------------------------------------------------


def parse_duration(text: str):
	"""'15m', '1 hr', '3d', '2 days' ... -> minutes, or None if it isn't a duration."""
	match = _DURATION.match((text or "").strip())
	if not match:
		return None
	return int(match.group(1)) * _UNIT_MINUTES[match.group(2)[0].lower()]


def format_minutes(minutes: int) -> str:
	if minutes % 1440 == 0:
		n = minutes // 1440
		return f"{n} day" + ("s" if n != 1 else "")
	if minutes % 60 == 0:
		return f"{minutes // 60} hr"
	return f"{minutes} min"


def standard_validity_presets(company) -> list[int]:
	"""Allowed Standard validities in minutes, from Estate Settings."""
	raw = get_setting(company, "standard_code_validity_options") or ""
	return [m for m in (parse_duration(line) for line in raw.splitlines()) if m]


def standard_default_validity(company) -> int:
	return parse_duration(get_setting(company, "standard_code_default_validity") or "") or 60


# -- who is a requester --------------------------------------------------------


def get_occupancy(contact: str, customer: str | None = None):
	"""The sender's currently-active Unit Occupant row (dict) or None."""
	rows = frappe.db.sql(
		"""
		select uo.name, uo.parent as unit, uo.contact, uo.customer, uo.role, uo.is_primary,
			uo.can_generate_codes, uo.can_generate_special_codes, uo.whatsapp_verified,
			u.company
		from `tabUnit Occupant` uo
		join `tabUnit` u on u.name = uo.parent
		where uo.parenttype = 'Unit' and uo.contact = %(contact)s
			and (%(customer)s is null or uo.customer = %(customer)s)
			and (uo.active_from is null or uo.active_from <= %(today)s)
			and (uo.active_to is null or uo.active_to >= %(today)s)
		order by uo.is_primary desc, (uo.role = 'Deputy') desc, uo.creation
		limit 1
		""",
		{"contact": contact, "customer": customer, "today": today()},
		as_dict=True,
	)
	return rows[0] if rows else None


def refusal_for_standard(occ) -> str | None:
	"""None if this occupancy may generate Standard codes, else the reason to send."""
	if not occ or not occ.whatsapp_verified or not occ.can_generate_codes:
		return "You're not authorised to generate access codes. Please contact the estate office."
	if get_customer_account_status(occ.customer, occ.unit)["status"] == "Suspended":
		return "Your account is suspended, so access codes can't be generated. Please contact the estate office."
	return None


def refusal_for_special(occ) -> str | None:
	if not occ or not occ.can_generate_special_codes:
		return "You're not authorised for special codes. Contact the estate manager."
	return refusal_for_standard(occ)


def refusal_for_creating(occ, special: bool = False) -> str | None:
	"""May this person create a code now? Their own right first, then an access hold on the unit, then suspension."""
	if occ and occ.whatsapp_verified and occ.can_generate_codes and (not special or occ.can_generate_special_codes):
		from estate_ops.access import hold

		held = hold.refusal(occ.unit)
		if held:
			return held
	return refusal_for_special(occ) if special else refusal_for_standard(occ)


def is_standard_eligible(contact, customer) -> bool:
	return refusal_for_standard(get_occupancy(contact, customer)) is None


def is_special_eligible(contact, customer) -> bool:
	return refusal_for_special(get_occupancy(contact, customer)) is None


def is_key(occ) -> bool:
	"""Primary Resident or Deputy: a verified one runs the household."""
	return bool(occ and occ.role in KEY_ROLES)


def is_primary_eligible(contact, customer) -> bool:
	"""ADD / REMOVE / USERS: the Primary Resident and the Deputy (verified)."""
	occ = get_occupancy(contact, customer)
	return bool(is_key(occ) and occ.whatsapp_verified)


def is_primary_only_eligible(contact, customer) -> bool:
	occ = get_occupancy(contact, customer)
	return bool(occ and occ.is_primary and occ.whatsapp_verified)


# -- creating codes ------------------------------------------------------------


def _new_code_digits() -> str:
	for _i in range(50):
		candidate = f"{secrets.randbelow(10**6):06d}"
		if not frappe.db.exists("Access Code", {"code": candidate, "status": "Active"}):
			return candidate
	frappe.throw(_("Could not allocate a unique access code, please try again."))


def create_code(
	unit: str,
	visitor: str,
	code_type: str = "Standard",
	validity_minutes: int | None = None,
	max_uses: int = 1,
	requested_by: str | None = None,
	issued_by: str | None = None,
):
	"""Creates and returns an Access Code. Eligibility of the *requester* is the
	caller's job (see refusal_for_*); bounds on uses/validity are enforced here
	and again in AccessCode.validate, so staff-created desk records obey them too."""
	from estate_ops.access import hold
	from estate_ops.licensing import enforce

	enforce.refuse_new_codes_on_hold()  # a licence hold blocks new codes; issued ones keep working (Q62)
	held = hold.current(unit)
	if held:  # desk-issued codes too: the gate refuses any code from a unit on hold
		frappe.throw(_("{0} is on access hold: no codes can be created for it.").format(unit))
	company = frappe.db.get_value("Unit", unit, "company")
	if code_type == "Standard":
		max_uses = 1
		validity_minutes = validity_minutes or standard_default_validity(company)
	valid_from = now_datetime()
	doc = frappe.get_doc(
		{
			"doctype": "Access Code",
			"unit": unit,
			"visitor": (visitor or "").strip()[:140],
			"code_type": code_type,
			"requested_by": requested_by,
			"issued_by": issued_by,
			"valid_from": valid_from,
			"valid_to": add_to_date(valid_from, minutes=validity_minutes),
			"max_uses": max_uses,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc


@frappe.whitelist()
def issue_code_as_staff(unit: str, visitor: str, code_type: str = "Standard", validity: str = "1h", max_uses: int = 1):
	"""Desk/staff path: Estate Administrator / Estate Office / System Manager can
	issue Standard or Special codes for a unit directly (staff, contractors,
	events). Same bounds as residents, no requester eligibility needed."""
	if not STAFF_ROLES & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	minutes = parse_duration(validity)
	if not minutes:
		frappe.throw(_("Validity must look like 15m, 6h or 3d."))
	from estate_ops.portal.self_dealing import staff_issued_code

	staff_issued_code(unit)  # refuses staff issuing codes for their own household
	doc = create_code(unit, visitor, code_type, minutes, int(max_uses), issued_by=frappe.session.user)
	return {"name": doc.name, "code": doc.code, "valid_to": str(doc.valid_to), "max_uses": doc.max_uses}


# -- describing / cancelling / expiring ---------------------------------------


def time_left_text(valid_to) -> str:
	seconds = int((get_datetime(valid_to) - now_datetime()).total_seconds())
	if seconds <= 0:
		return "expired"
	minutes = max(1, seconds // 60)
	if minutes < 60:
		return f"{minutes} min"
	hours, mins = divmod(minutes, 60)
	if hours < 24:
		return f"{hours} hr {mins} min" if mins else f"{hours} hr"
	days, hrs = divmod(hours, 24)
	return f"{days} day(s) {hrs} hr" if hrs else f"{days} day(s)"


def describe_for_resident(doc) -> str:
	until = format_datetime(doc.valid_to, "d MMM, h:mm a")
	lines = [f"Access code: {doc.code}", f"Visitor: {doc.visitor}"]
	if doc.code_type == "Special":
		lines.append(f"Special code: {doc.max_uses - doc.uses_count} of {doc.max_uses} uses remaining.")
	else:
		lines.append("Standard code: one entry only.")
	lines.append(f"Valid until {until} ({time_left_text(doc.valid_to)} left).")
	return "\n".join(lines)


def cancel_codes(contact: str, reason: str, special_only: bool = False, unit: str | None = None) -> int:
	"""Cancels a requester's Active codes immediately. Returns how many."""
	filters = {"requested_by": contact, "status": "Active"}
	if special_only:
		filters["code_type"] = "Special"
	if unit:
		filters["unit"] = unit
	names = frappe.get_all("Access Code", filters=filters, pluck="name")
	for name in names:
		frappe.db.set_value(
			"Access Code", name, {"status": "Cancelled", "cancel_reason": reason[:140]}, update_modified=True
		)
	return len(names)


def cancel_code_for_household(code_name: str, unit: str, by_label: str) -> str:
	"""A Primary Resident or Deputy cancels one active code of their own household. Records
	who and when; the gate stops accepting it at once (it only honours Active codes)."""
	doc = frappe.get_doc("Access Code", code_name, for_update=True)
	if doc.unit != unit:
		frappe.throw(_("That code does not belong to your household."), frappe.PermissionError)
	if doc.status != "Active":
		frappe.throw(_("Only an active code can be cancelled."))
	doc.status = "Cancelled"
	doc.cancel_reason = f"Cancelled by {by_label}"[:140]
	doc.cancelled_by = by_label[:140]
	doc.cancelled_on = now_datetime()
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	return doc.status


def cancel_unit_codes(unit: str, reason: str) -> int:
	"""Cancels every Active code of a unit (all requesters, Standard and Special)."""
	names = frappe.get_all("Access Code", filters={"unit": unit, "status": "Active"}, pluck="name")
	for name in names:
		frappe.db.set_value("Access Code", name, {"status": "Cancelled", "cancel_reason": reason[:140]}, update_modified=True)
	return len(names)


@services.job("access_codes")
def expire_codes():
	"""Scheduled (every 5 min, hooks.py): Active codes past valid_to -> Expired.
	Verification also checks expiry itself, so this is housekeeping."""
	frappe.db.sql(
		"update `tabAccess Code` set status='Expired' where status='Active' and valid_to < %s",
		now_datetime(),
	)
	frappe.db.commit()


@frappe.whitelist()
def cancel_code_as_staff(name: str, reason: str = "Cancelled by staff"):
	if not STAFF_ROLES & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	doc = frappe.get_doc("Access Code", name, for_update=True)
	if doc.status != "Active":
		frappe.throw(_("Only an Active code can be cancelled."))
	doc.status = "Cancelled"
	doc.cancel_reason = (reason or "")[:140]
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	return doc.status
