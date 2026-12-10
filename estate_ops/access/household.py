"""WhatsApp-facing logic for CODE / SPECIAL / CODES / ADD / REMOVE.

Every function takes the already-resolved (contact, customer) of a verified,
currently-active occupant and returns the reply text.
"""

import frappe
from frappe.utils import add_days, add_to_date, format_date, get_datetime, getdate, now_datetime, today

from estate_ops.access import history, service
from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.whatsapp import audience as aud
from estate_ops.whatsapp import client, notify
from estate_ops.whatsapp.contacts import active_contact_for_phone, normalize_phone, resolve_active_occupant_row
from estate_ops.whatsapp.ratelimit import check_rate_limit

LIMIT_REPLY = "This household already has {0} authorised users. Remove one first."


# -- CODE / SPECIAL / CODES -----------------------------------------------------


def make_standard_code(contact, customer, visitor, minutes=None):
	"""(code, None) or (None, refusal). The one rule set behind WhatsApp CODE and the portal."""
	occ = service.get_occupancy(contact, customer)
	refusal = service.refusal_for_creating(occ)
	if refusal:
		return None, refusal
	visitor = (visitor or "").strip()
	if not visitor:
		return None, "Please give the visitor's name, e.g. CODE John Smith  (or CODE John Smith 6h)."
	if minutes is not None:
		presets = service.standard_validity_presets(occ.company)
		if minutes not in presets:
			options = ", ".join(service.format_minutes(m) for m in presets)
			return None, f"Standard codes can be valid for: {options}. Example: CODE John Smith 6h"
	code = service.create_code(
		occ.unit, visitor, "Standard", minutes or service.standard_default_validity(occ.company), requested_by=contact,
	)
	frappe.db.commit()
	return code, None


def make_special_code(contact, customer, visitor, uses, minutes):
	occ = service.get_occupancy(contact, customer)
	refusal = service.refusal_for_creating(occ, special=True)
	if refusal:
		return None, refusal
	max_uses = int(get_setting(occ.company, "special_code_max_uses"))
	max_days = int(get_setting(occ.company, "special_code_max_validity_days"))
	if not 1 <= uses <= max_uses:
		return None, f"A special code can have between 1 and {max_uses} uses."
	if minutes > max_days * 1440:
		return None, f"A special code can be valid for at most {max_days} days."
	if not (visitor or "").strip():
		return None, "Please give the visitor's name."
	code = service.create_code(occ.unit, visitor.strip(), "Special", minutes, uses, requested_by=contact)
	frappe.db.commit()
	return code, None


def request_standard_code(contact, customer, args) -> str:
	occ = service.get_occupancy(contact, customer)
	refusal = service.refusal_for_creating(occ)
	if refusal:
		return refusal
	tokens = (args or "").split()
	minutes = None
	if tokens and service.parse_duration(tokens[-1]) is not None:
		minutes = service.parse_duration(tokens[-1])
		tokens = tokens[:-1]
	code, error = make_standard_code(contact, customer, " ".join(tokens), minutes)
	return error or service.describe_for_resident(code)


def request_special_code(contact, customer, args) -> str:
	occ = service.get_occupancy(contact, customer)
	refusal = service.refusal_for_creating(occ, special=True)
	if refusal:
		return refusal
	usage = "Usage: SPECIAL <visitor> <uses> <validity>, e.g. SPECIAL Plumbers 4 3d"
	tokens = (args or "").split()
	if len(tokens) < 3:
		return usage
	minutes = service.parse_duration(tokens[-1])
	if minutes is None or not tokens[-2].isdigit():
		return usage
	code, error = make_special_code(contact, customer, " ".join(tokens[:-2]), int(tokens[-2]), minutes)
	return error or service.describe_for_resident(code)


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


def codes_report(contact, customer, weeks):
	"""(pdf tuple, None) or (None, message). The same PDF for WhatsApp CODES REPORT and the portal."""
	occ = service.get_occupancy(contact, customer)
	refusal = service.refusal_for_standard(occ)
	if refusal:
		return None, refusal
	is_primary = service.is_key(occ)  # the Primary Resident and the Deputy see the whole household
	period_from, period_to = history.weeks_window(weeks)
	rows = history.collect(unit=occ.unit, requested_by=None if is_primary else contact, from_datetime=period_from)
	if not rows:
		return None, f"You have no access codes in the last {weeks} week(s)."
	if not check_rate_limit(f"codes_report:{contact}", limit=REPORTS_PER_DAY, window_seconds=86400):
		return None, f"You can request up to {REPORTS_PER_DAY} code reports a day. Please try again tomorrow."
	company_name = frappe.db.get_value("Company", occ.company, "company_name") or occ.company
	requester = frappe.db.get_value("Contact", contact, "full_name") or contact
	pdf = history.build_pdf(
		estate=company_name, unit=occ.unit, requester=requester,
		scope="all codes for the household" if is_primary else "codes created by you",
		weeks=weeks, period_from=period_from, period_to=period_to, rows=rows,
	)
	filename = f"Access-codes-{occ.unit}-{frappe.utils.today()}.pdf".replace(" ", "-")
	return ("pdf", pdf, filename, f"Access code history - last {weeks} week(s), {len(rows)} code(s)"), None


def request_codes_report(contact, customer, args):
	"""`CODES REPORT [1w|2w|3w|4w]`: a PDF of the access code history. The Primary Resident
	and the Deputy get every code for the household; other authorised requesters get only
	the codes they created. Returns a reply part (text, or a ("pdf", ...) tuple)."""
	weeks = history.parse_period_weeks(args)
	if weeks is None:
		return history.PERIOD_HINT
	result, message = codes_report(contact, customer, weeks)
	return message or result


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


def active_members(unit: str) -> list:
	"""Active occupants of the unit in list order (primary first). The same
	query drives USERS and REMOVE <n>, so the numbers always agree."""
	return frappe.db.sql(
		"""
		select uo.name, uo.contact, uo.role, uo.is_primary, uo.whatsapp_verified, uo.can_generate_codes,
			uo.can_generate_special_codes, uo.active_from, uo.authorised_on,
			c.full_name, c.mobile_no
		from `tabUnit Occupant` uo
		left join `tabContact` c on c.name = uo.contact
		where uo.parenttype = 'Unit' and uo.parent = %(unit)s
			and (uo.active_from is null or uo.active_from <= %(today)s)
			and (uo.active_to is null or uo.active_to >= %(today)s)
		order by uo.is_primary desc, uo.idx
		""",
		{"unit": unit, "today": today()},
		as_dict=True,
	)


SNAPSHOT_TTL = 24 * 3600


def _snapshot_key(contact):
	return f"estate_ops:users_snapshot:{contact}"


def _save_snapshot(contact, rows):
	"""Remember which people (by occupant-row identity, in order) this sender was last shown."""
	frappe.cache.set_value(_snapshot_key(contact), [r.name for r in rows], expires_in_sec=SNAPSHOT_TTL)


def list_members(contact, customer) -> str:
	"""`USERS` / `LIST`: the Primary Resident's view of the household. Everyone else
	is declined (commands.dispatch) with "Only the primary resident, <name>, can view
	or manage household members."."""
	occ = _primary_occupancy(contact, customer)
	if not occ:
		return not_primary_reply(contact, customer)

	rows = active_members(occ.unit)
	_save_snapshot(contact, rows)  # REMOVE <n> refers to exactly this list
	limit = int(get_setting(occ.company, "max_code_requesters_per_unit"))
	authorised = sum(1 for r in rows if r.can_generate_codes)
	lines = [f"Household members - {occ.unit}", f"{authorised} of {limit} authorised to request codes", ""]
	lines.append("\n\n".join(_member_block(i, r) for i, r in enumerate(rows, 1)))
	lines.append("")
	if occ.is_primary:
		lines.append("To appoint a deputy: DEPUTY <number> (DEPUTY REMOVE to end it).")
	lines.append("To remove someone: REMOVE <number> (e.g. REMOVE 2). To add: ADD <phone> <name>.")
	return "\n".join(lines)


# -- ADD / REMOVE ---------------------------------------------------------------


def _wa_id(phone_digits: str) -> str:
	"""A Nigerian local number (0803...) -> international digits (234803...)."""
	if len(phone_digits) == 11 and phone_digits.startswith("0"):
		return "234" + phone_digits[1:]
	return phone_digits


def not_primary_reply(contact, customer) -> str:
	"""Household and Staff members are told that only the primary resident can do this."""
	return aud.decline_message(aud.MEMBER, "household", contact, customer)


def _primary_occupancy(contact, customer):
	"""The Primary Resident's or the Deputy's verified occupancy: both run the household."""
	occ = service.get_occupancy(contact, customer)
	if not service.is_key(occ) or not occ.whatsapp_verified:
		return None
	return occ


def add_requester(contact, customer, args) -> str:
	occ = _primary_occupancy(contact, customer)
	if not occ:
		return not_primary_reply(contact, customer)

	phone_raw, _, name = (args or "").strip().partition(" ")
	digits = "".join(ch for ch in phone_raw if ch.isdigit())
	name = name.strip()
	if len(digits) < 10 or not name:
		return "Usage: ADD <phone> <name>, e.g. ADD 08031234567 Ada Okafor"

	# A number that already belongs to any active household can't be added
	# (and we don't say whose, to avoid leaking who lives where).
	if resolve_active_occupant_row(digits) or active_contact_for_phone(digits):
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

	adder = frappe.db.get_value("Contact", contact, "first_name") or "A resident"
	reached = _send_verification_prompt(digits, first, occ.unit, new_contact.name, occ.company, adder)
	tail = (
		f"{first} has been sent a message to confirm their number."
		if reached
		else f"Ask {first} to send HI to this number to confirm their number."
	)
	return f"Added {name} ({digits}) to your household. {tail} They can request access codes once confirmed."


def _send_verification_prompt(digits: str, first_name: str, unit: str, contact=None, company=None, adder=None) -> bool:
	"""Best effort. WhatsApp only allows free-form messages to someone who
	messaged us in the last 24h (anything else needs an approved template),
	so a failure here is expected and not an error: the primary occupant is
	told to have them send HI, which starts the normal YES/NO flow."""
	if contact and notify.send_household_invite(company, contact, adder or "A resident", unit):
		return True  # approved invitation template (works outside the 24h window)
	try:
		response = client.send_text_message(
			_wa_id(digits),
			f"Hi {first_name}, you've been added to {unit} on the estate WhatsApp line. Reply HI to confirm this is your number.",
		)
		from estate_ops.whatsapp.delivery import message_id_of

		notify._log("household_invite_text", "Sent", "WhatsApp", ("Contact", contact) if contact else None, contact, "free text", message_id=message_id_of(response))
		return True
	except Exception:
		frappe.log_error(title="ADD: verification prompt not delivered", message=f"{digits} / {unit}")
		return False


CONFIRM_TTL_SECONDS = 600  # a REMOVE confirmation lasts 10 minutes
SELF_REMOVE_REPLY = (
	"The primary resident can't be removed through WhatsApp. Please contact the estate office."
)


def _pending_key(contact):
	return f"estate_ops:remove_pending:{contact}"


def _describe_member(row) -> str:
	return f"{row.full_name or row.contact} ({row.role or 'Member'}, {mask_phone(row.mobile_no)})"


def remove_requester(contact, customer, args) -> str:
	"""`REMOVE <n>` (n-th person in the USERS list you were last shown) or
	`REMOVE <phone>`. Never removes straight away: it asks for YES first."""
	occ = _primary_occupancy(contact, customer)
	if not occ:
		return not_primary_reply(contact, customer)

	arg = (args or "").strip()
	if not arg:
		return "Usage: REMOVE <number> (e.g. REMOVE 2, from the USERS list) or REMOVE <phone>."

	rows = active_members(occ.unit)
	if arg.isdigit() and len(arg) <= 3:
		target = _resolve_by_number(contact, occ, rows, int(arg))
		if isinstance(target, str):
			return target  # a refusal / re-shown list
	else:
		digits = normalize_phone(arg)
		if len(digits) < 10:
			return "Usage: REMOVE <number> (e.g. REMOVE 2, from the USERS list) or REMOVE <phone>."
		target = next((r for r in rows if normalize_phone(r.mobile_no or "") == digits), None)
		if target and (target.contact == contact or target.is_primary):
			return SELF_REMOVE_REPLY
		if not target:
			return "I couldn't find that number among the people in your household. Send USERS to see the list."

	frappe.cache.set_value(
		_pending_key(contact),
		{
			"row": target.name,
			"contact": target.contact,
			"unit": occ.unit,
			"expires_at": str(add_to_date(now_datetime(), seconds=CONFIRM_TTL_SECONDS)),
		},
		expires_in_sec=3600,  # kept past expiry so a late YES gets a clear "expired" answer
	)
	return f"Remove {_describe_member(target)}? Reply YES to confirm or NO to cancel."


def _resolve_by_number(contact, occ, rows, number):
	"""The member the sender means by `REMOVE <number>`, or a reply string.

	Identity, not position: the number refers to the list as the sender last saw
	it (their USERS snapshot). If the household changed since, the list is shown
	again instead of acting on whoever now sits at that position."""
	snapshot = frappe.cache.get_value(_snapshot_key(contact)) or []
	seen = snapshot or [r.name for r in rows]
	if not 1 <= number <= len(seen):
		return f"No member number {number} — send USERS to see the list."

	chosen = seen[number - 1]
	primary_row = next((r for r in rows if r.is_primary), None)
	own_row = next((r for r in rows if r.contact == contact), None)
	if chosen in {x.name for x in (primary_row, own_row) if x}:
		return SELF_REMOVE_REPLY

	current = [r.name for r in rows]
	if not snapshot or snapshot != current:
		return "Your household list has changed, so I haven't removed anyone.\n\n" + list_members(contact, occ.customer) + "\n\nSend REMOVE <number> again."
	return next(r for r in rows if r.name == chosen)


def _resolve_member(contact, occ, rows, number):
	"""The member `DEPUTY <number>` means: the n-th person in the USERS list this sender was
	last shown (identity, not position), or a reply string."""
	snapshot = frappe.cache.get_value(_snapshot_key(contact)) or []
	if not snapshot or snapshot != [r.name for r in rows]:
		return "Send USERS first, then DEPUTY <number> using the number from that list.\n\n" + list_members(contact, occ.customer)
	if not 1 <= number <= len(snapshot):
		return f"No member number {number} — send USERS to see the list."
	return next(r for r in rows if r.name == snapshot[number - 1])


def deputy_command(contact, customer, args) -> str:
	"""`DEPUTY <member number or phone>` appoints; `DEPUTY REMOVE` ends it. Primary Resident
	only; always asks YES/NO first, like REMOVE."""
	occ = service.get_occupancy(contact, customer)
	if not occ or not occ.is_primary or not occ.whatsapp_verified:
		return aud.decline_message(aud.PRIMARY, "deputy", contact, customer)
	arg = (args or "").strip()
	usage = "Usage: DEPUTY <number> (from USERS) or DEPUTY <phone>. To end a deputy: DEPUTY REMOVE."
	if not arg:
		return usage
	rows = active_members(occ.unit)
	if arg.upper() in ("REMOVE", "NONE", "END"):
		current = next((r for r in rows if r.role == "Deputy"), None)
		if not current:
			return "This household has no deputy."
		pending = {"action": "dismiss", "row": current.name, "contact": current.contact, "unit": occ.unit}
		prompt = f"End {current.full_name or current.contact} as deputy? They will become a household member. Reply YES to confirm or NO to cancel."
	else:
		if arg.isdigit() and len(arg) <= 3:
			target = _resolve_member(contact, occ, rows, int(arg))
			if isinstance(target, str):
				return target
		else:
			digits = normalize_phone(arg)
			target = next((r for r in rows if len(digits) >= 10 and normalize_phone(r.mobile_no or "") == digits), None)
			if not target:
				return "I couldn't find that number among the people in your household. Send USERS to see the list."
		if target.is_primary or target.contact == contact:
			return "The primary resident can't be made deputy."
		if target.role == "Deputy":
			return f"{target.full_name or target.contact} is already your deputy."
		if not target.whatsapp_verified:
			return f"{target.full_name or target.contact} must first confirm their WhatsApp number. Ask them to reply YES to our message, then try again."
		if any(r.role == "Deputy" for r in rows):
			return "This household already has a deputy. Send DEPUTY REMOVE first."
		pending = {"action": "appoint", "row": target.name, "contact": target.contact, "unit": occ.unit}
		prompt = f"Make {_describe_member(target)} your deputy? They can then run the household like you (portal, bills, issues, codes), but cannot remove you. Reply YES to confirm or NO to cancel."
	pending["expires_at"] = str(add_to_date(now_datetime(), seconds=CONFIRM_TTL_SECONDS))
	frappe.cache.set_value(_pending_key(contact), pending, expires_in_sec=3600)
	return prompt


def handle_confirmation(contact, customer, answer: str):
	"""YES / NO to a pending REMOVE. Returns the reply, or None if there is
	nothing pending (the caller then treats the word like any other message)."""
	pending = frappe.cache.get_value(_pending_key(contact))
	if not pending:
		return None
	frappe.cache.delete_value(_pending_key(contact))  # one answer settles it

	action = pending.get("action", "remove")
	if answer.upper() == "NO":
		return "Cancelled. Nothing was changed." if action != "remove" else "Cancelled. Nobody was removed."
	if get_datetime(pending["expires_at"]) < now_datetime():
		if action == "remove":
			return "That confirmation expired, so nobody was removed. Send REMOVE <number> again if you still want to."
		return "That confirmation expired, so nothing was changed. Send the command again if you still want to."

	occ = _primary_occupancy(contact, customer)
	if not occ or occ.unit != pending["unit"]:
		return not_primary_reply(contact, customer)
	if action in ("appoint", "dismiss"):
		if not occ.is_primary:  # a Deputy can't appoint or remove a Deputy
			return aud.decline_message(aud.PRIMARY, "deputy", contact, customer)
		from estate_ops.access import deputy

		by = deputy.actor_label(contact, "WhatsApp")
		try:
			if action == "appoint":
				name = deputy.appoint_deputy(occ.unit, pending["row"], by)
				return f"{name} is now your deputy and has been told."
			name = deputy.remove_deputy(occ.unit, by)
			return f"{name} is no longer your deputy and has been told."
		except frappe.ValidationError as e:
			return frappe.utils.strip_html(str(e))
	return _do_remove(contact, occ, pending)


def _do_remove(contact, occ, pending) -> str:
	unit = frappe.get_doc("Unit", occ.unit)
	row = next((r for r in unit.occupants if r.name == pending["row"] and r.contact == pending["contact"]), None)
	still_active = row and not (row.active_to and str(row.active_to) < today())
	if not still_active:
		return "That person is no longer in the household, so nothing was changed. Send USERS to see the list."
	if row.is_primary or row.contact == contact:
		return SELF_REMOVE_REPLY

	name = frappe.db.get_value("Contact", row.contact, "full_name") or row.contact
	role = row.role or "Member"
	codes = frappe.db.count("Access Code", {"requested_by": row.contact, "unit": occ.unit, "status": "Active"})

	row.can_generate_codes = 0
	row.can_generate_special_codes = 0
	# Occupancy queries treat active_to >= today as active, so yesterday is what
	# makes this immediate. Unit.on_update cancels their unused codes.
	row.active_to = add_days(today(), -1)
	unit.save(ignore_permissions=True)
	frappe.db.commit()

	limit = int(get_setting(occ.company, "max_code_requesters_per_unit"))
	authorised = sum(1 for r in active_members(occ.unit) if r.can_generate_codes)
	return (
		f"Removed {name} ({role}). {codes} unused access code(s) cancelled.\n"
		f"Household now: {authorised} of {limit} authorised."
	)
