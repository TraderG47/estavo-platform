"""WhatsApp-facing logic for CODE / SPECIAL / CODES / ADD / REMOVE.

Every function takes the already-resolved (contact, customer) of a verified,
currently-active occupant and returns the reply text.
"""

import frappe
from frappe.utils import add_days, format_date, getdate, now_datetime, today

from estate_ops.access import history, service
from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.whatsapp import client
from estate_ops.whatsapp.contacts import normalize_phone, resolve_active_occupant_row
from estate_ops.whatsapp.ratelimit import check_rate_limit

NOT_PRIMARY_REPLY = "Only the primary occupant can manage who is authorised in your household."
LIMIT_REPLY = "This household already has {0} authorised users. Remove one first."


# -- CODE / SPECIAL / CODES -----------------------------------------------------


def request_standard_code(contact, customer, args) -> str:
	occ = service.get_occupancy(contact, customer)
	refusal = service.refusal_for_standard(occ)
	if refusal:
		return refusal

	tokens = (args or "").split()
	minutes = None
	if tokens and service.parse_duration(tokens[-1]) is not None:
		requested = service.parse_duration(tokens[-1])
		presets = service.standard_validity_presets(occ.company)
		if requested not in presets:
			options = ", ".join(service.format_minutes(m) for m in presets)
			return f"Standard codes can be valid for: {options}. Example: CODE John Smith 6h"
		minutes = requested
		tokens = tokens[:-1]
	visitor = " ".join(tokens)
	if not visitor:
		return "Please give the visitor's name, e.g. CODE John Smith  (or CODE John Smith 6h)."

	code = service.create_code(
		occ.unit, visitor, "Standard", minutes or service.standard_default_validity(occ.company),
		requested_by=contact,
	)
	frappe.db.commit()
	return service.describe_for_resident(code)


def request_special_code(contact, customer, args) -> str:
	occ = service.get_occupancy(contact, customer)
	refusal = service.refusal_for_special(occ)
	if refusal:
		return refusal

	usage = "Usage: SPECIAL <visitor> <uses> <validity>, e.g. SPECIAL Plumbers 4 3d"
	tokens = (args or "").split()
	if len(tokens) < 3:
		return usage
	minutes = service.parse_duration(tokens[-1])
	if minutes is None or not tokens[-2].isdigit():
		return usage
	uses = int(tokens[-2])
	visitor = " ".join(tokens[:-2])

	max_uses = int(get_setting(occ.company, "special_code_max_uses"))
	max_days = int(get_setting(occ.company, "special_code_max_validity_days"))
	if not 1 <= uses <= max_uses:
		return f"A special code can have between 1 and {max_uses} uses."
	if minutes > max_days * 1440:
		return f"A special code can be valid for at most {max_days} days."

	code = service.create_code(
		occ.unit, visitor, "Special", minutes, uses, requested_by=contact
	)
	frappe.db.commit()
	return service.describe_for_resident(code)


def list_active_codes(contact, customer) -> str:
	occ = service.get_occupancy(contact, customer)
	refusal = service.refusal_for_standard(occ)
	if refusal:
		return refusal
	service.expire_codes()
	codes = frappe.get_all(
		"Access Code",
		filters={"unit": occ.unit, "status": "Active"},
		fields=["name"],
		order_by="valid_to asc",
		limit=20,
	)
	if not codes:
		return "You have no active access codes. Reply CODE <visitor> to create one."
	lines = ["Active access codes for your home:"]
	for row in codes:
		doc = frappe.get_doc("Access Code", row.name)
		uses = f", {doc.max_uses - doc.uses_count}/{doc.max_uses} uses left" if doc.code_type == "Special" else ""
		lines.append(f"{doc.code} - {doc.visitor} ({doc.code_type}{uses}, {service.time_left_text(doc.valid_to)} left)")
	return "\n".join(lines)


REPORTS_PER_DAY = 5


def request_codes_report(contact, customer, args):
	"""`CODES REPORT [1w|2w|3w|4w]`: a PDF of the access code history. The primary
	occupant gets every code for the household; other authorised requesters get
	only the codes they created. Returns a reply part (text, or a ("pdf", ...)
	tuple that send_reply delivers as a WhatsApp document)."""
	occ = service.get_occupancy(contact, customer)
	refusal = service.refusal_for_standard(occ)
	if refusal:
		return refusal

	weeks = history.parse_period_weeks(args)
	if weeks is None:
		return history.PERIOD_HINT

	is_primary = bool(occ.is_primary)
	period_from, period_to = history.weeks_window(weeks)
	rows = history.collect(
		unit=occ.unit,
		requested_by=None if is_primary else contact,
		from_datetime=period_from,  # no upper bound needed: nothing is created in the future
	)
	if not rows:
		return f"You have no access codes in the last {weeks} week(s)."

	if not check_rate_limit(f"codes_report:{contact}", limit=REPORTS_PER_DAY, window_seconds=86400):
		return f"You can request up to {REPORTS_PER_DAY} code reports a day. Please try again tomorrow."

	company_name = frappe.db.get_value("Company", occ.company, "company_name") or occ.company
	requester = frappe.db.get_value("Contact", contact, "full_name") or contact
	pdf = history.build_pdf(
		estate=company_name,
		unit=occ.unit,
		requester=requester,
		scope="all codes for the household" if is_primary else "codes created by you",
		weeks=weeks,
		period_from=period_from,
		period_to=period_to,
		rows=rows,
	)
	filename = f"Access-codes-{occ.unit}-{frappe.utils.today()}.pdf".replace(" ", "-")
	return ("pdf", pdf, filename, f"Access code history - last {weeks} week(s), {len(rows)} code(s)")


# -- USERS / LIST ---------------------------------------------------------------


def mask_phone(phone: str) -> str:
	"""0803•••3624: local format, first four and last four digits only."""
	digits = "".join(ch for ch in (phone or "") if ch.isdigit())
	if digits.startswith("234") and len(digits) == 13:
		digits = "0" + digits[3:]
	if len(digits) < 9:
		return "•" * len(digits) if digits else "-"
	return digits[:4] + "•" * (len(digits) - 8) + digits[-4:]


def _yes(flag) -> str:
	return "Yes" if flag else "No"


def _member_block(index, row) -> str:
	added = row.authorised_on or row.active_from
	return "\n".join(
		[
			f"{index}. {row.full_name or row.contact} ({row.role or 'Member'})",
			f"   Primary: {_yes(row.is_primary)}",
			f"   Phone: {mask_phone(row.mobile_no)}",
			f"   WhatsApp verified: {_yes(row.whatsapp_verified)}",
			f"   Can request codes: {_yes(row.can_generate_codes)}",
			f"   Special-code right: {_yes(row.can_generate_special_codes)}",
			f"   Added: {format_date(getdate(added), 'd MMM yyyy') if added else '-'}",
		]
	)


def list_members(contact, customer) -> str:
	"""`USERS` / `LIST`. The primary occupant sees every active member of the
	household; anyone else sees only their own entry and who the primary is."""
	occ = service.get_occupancy(contact, customer)
	if not occ:
		return "This number isn't registered, contact the estate office."

	rows = frappe.db.sql(
		"""
		select uo.contact, uo.role, uo.is_primary, uo.whatsapp_verified, uo.can_generate_codes,
			uo.can_generate_special_codes, uo.active_from, uo.authorised_on,
			c.full_name, c.mobile_no
		from `tabUnit Occupant` uo
		left join `tabContact` c on c.name = uo.contact
		where uo.parenttype = 'Unit' and uo.parent = %(unit)s
			and (uo.active_from is null or uo.active_from <= %(today)s)
			and (uo.active_to is null or uo.active_to >= %(today)s)
		order by uo.is_primary desc, uo.idx
		""",
		{"unit": occ.unit, "today": today()},
		as_dict=True,
	)

	if occ.is_primary:
		limit = int(get_setting(occ.company, "max_code_requesters_per_unit"))
		authorised = sum(1 for r in rows if r.can_generate_codes)
		lines = [f"Household members - {occ.unit}", f"{authorised} of {limit} authorised to request codes", ""]
		lines.append("\n\n".join(_member_block(i, r) for i, r in enumerate(rows, 1)))
		lines += ["", "To change who is authorised: ADD <phone> <name> / REMOVE <phone>"]
		return "\n".join(lines)

	mine = next((r for r in rows if r.contact == contact), None)
	primary = next((r for r in rows if r.is_primary), None)
	lines = [f"Your entry - {occ.unit}", "", _member_block(1, mine)] if mine else [f"Your entry - {occ.unit}"]
	if primary:
		lines += ["", f"Primary occupant: {primary.full_name or primary.contact}"]
	lines += ["", "Only the primary occupant can ADD or REMOVE people."]
	return "\n".join(lines)


# -- ADD / REMOVE ---------------------------------------------------------------


def _wa_id(phone_digits: str) -> str:
	"""A Nigerian local number (0803...) -> international digits (234803...)."""
	if len(phone_digits) == 11 and phone_digits.startswith("0"):
		return "234" + phone_digits[1:]
	return phone_digits


def _primary_occupancy(contact, customer):
	occ = service.get_occupancy(contact, customer)
	if not occ or not occ.is_primary or not occ.whatsapp_verified:
		return None
	return occ


def add_requester(contact, customer, args) -> str:
	occ = _primary_occupancy(contact, customer)
	if not occ:
		return NOT_PRIMARY_REPLY

	phone_raw, _, name = (args or "").strip().partition(" ")
	digits = "".join(ch for ch in phone_raw if ch.isdigit())
	name = name.strip()
	if len(digits) < 10 or not name:
		return "Usage: ADD <phone> <name>, e.g. ADD 08031234567 Ada Okafor"

	# A number that already belongs to any active household can't be added
	# (and we don't say whose, to avoid leaking who lives where).
	if resolve_active_occupant_row(digits):
		return "That number is already registered with the estate, so it can't be added here. Please contact the estate office."

	first, _, last = name.partition(" ")
	new_contact = frappe.get_doc(
		{
			"doctype": "Contact",
			"first_name": first[:100],
			"last_name": last[:100],
			"phone_nos": [{"phone": digits, "is_primary_phone": 1, "is_primary_mobile_no": 1}],
		}
	)
	new_contact.append("links", {"link_doctype": "Customer", "link_name": occ.customer})
	new_contact.insert(ignore_permissions=True)

	unit = frappe.get_doc("Unit", occ.unit)
	unit.append(
		"occupants",
		{
			"contact": new_contact.name,
			"customer": occ.customer,
			"role": "Household",
			"is_primary": 0,
			"can_generate_codes": 1,
			"active_from": today(),
			"authorised_by": contact,
			"authorised_on": now_datetime(),
			"whatsapp_verified": 0,
		},
	)
	try:
		unit.save(ignore_permissions=True)
	except frappe.ValidationError:
		frappe.db.rollback()
		return LIMIT_REPLY.format(int(get_setting(occ.company, "max_code_requesters_per_unit")))
	frappe.db.commit()

	reached = _send_verification_prompt(digits, first, occ.unit)
	tail = (
		f"{first} has been sent a message to confirm their number."
		if reached
		else f"Ask {first} to send HI to this number to confirm their number."
	)
	return f"Added {name} ({digits}) to your household. {tail} They can request access codes once confirmed."


def _send_verification_prompt(digits: str, first_name: str, unit: str) -> bool:
	"""Best effort. WhatsApp only allows free-form messages to someone who
	messaged us in the last 24h (anything else needs an approved template),
	so a failure here is expected and not an error: the primary occupant is
	told to have them send HI, which starts the normal YES/NO flow."""
	try:
		client.send_text_message(
			_wa_id(digits),
			f"Hi {first_name}, you've been added to {unit} on the estate WhatsApp line. Reply HI to confirm this is your number.",
		)
		return True
	except Exception:
		frappe.log_error(title="ADD: verification prompt not delivered", message=f"{digits} / {unit}")
		return False


def remove_requester(contact, customer, args) -> str:
	occ = _primary_occupancy(contact, customer)
	if not occ:
		return NOT_PRIMARY_REPLY

	target = normalize_phone((args or "").strip())
	if len(target) < 10:
		return "Usage: REMOVE <phone>, e.g. REMOVE 08031234567"

	unit = frappe.get_doc("Unit", occ.unit)
	row = None
	for candidate in unit.occupants:
		if candidate.contact == contact or candidate.is_primary:
			continue
		if candidate.active_to and str(candidate.active_to) < today():
			continue
		mobile = frappe.db.get_value("Contact", candidate.contact, "mobile_no") or ""
		if normalize_phone(mobile) == target:
			row = candidate
			break
	if not row:
		return "I couldn't find that number among the people you've authorised."

	name = frappe.db.get_value("Contact", row.contact, "first_name") or "That person"
	row.can_generate_codes = 0
	row.can_generate_special_codes = 0
	if row.role == "Household":
		# Occupancy queries treat active_to >= today as active, so yesterday is
		# what makes this immediate (they're no longer part of the household).
		row.active_to = add_days(today(), -1)
	unit.save(ignore_permissions=True)  # Unit.on_update cancels their unused codes
	frappe.db.commit()
	return f"Removed {name}. Their unused access codes have been cancelled."
