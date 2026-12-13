import frappe

from estate_ops.whatsapp import commands, optin
from estate_ops.utils.address import unit_address
from estate_ops.whatsapp.contacts import normalize_phone, owner_record

MAX_PROMPTS = 3  # unanswered prompts before the number is flagged to the estate office
DEFAULT_EXPIRY_HOURS = 24
OFFICE_FALLBACK_EMAIL = "support@kingsbayestate.com.ng"

# Neutral on purpose: says nothing about who lives where or who is on file.
NO_REPLY_ACK = (
	"Thanks for letting us know. This number won't be linked to that household. "
	"If you live in Kingsbay, please contact the estate office."
)


def handle_unverified_message(row: dict, message_body: str):
	"""Entry point for a message from a currently-active but not-yet-
	whatsapp_verified occupant. Returns reply_parts (same shape commands.py
	uses). Never reveals any account data — only YES/NO on the prompt.

	* NO: nothing is deleted; the number is blocked (recorded on the Contact), the
	  office is told, and the number gets the "not registered" reply until the
	  office edits the record.
	* No reply: the prompt lapses after the configured hours; the next message sends
	  it again, up to MAX_PROMPTS times, then the number is flagged and blocked the
	  same way.
	"""
	if is_blocked(row.contact):
		return [commands.UNREGISTERED_REPLY]

	reply = (message_body or "").strip().upper()
	if reply == "YES":
		return _confirm(row)
	if reply == "NO":
		return _deny(row)

	state = frappe.db.get_value(
		"Unit Occupant", row.name, ["verification_prompt_sent_on", "verification_prompt_count"], as_dict=True
	)
	if state.verification_prompt_sent_on and not _expired(state.verification_prompt_sent_on, row.unit):
		return [_prompt_text(row)]  # still waiting for their answer: ask again, not counted
	if (state.verification_prompt_count or 0) >= MAX_PROMPTS:
		_flag_no_reply(row)
		return [commands.UNREGISTERED_REPLY]
	return _send_prompt(row)


def expiry_hours(unit: str) -> int:
	company = frappe.db.get_value("Unit", unit, "company")
	hours = company and frappe.db.get_value("Estate Settings", company, "verification_expiry_hours")
	return int(hours or DEFAULT_EXPIRY_HOURS)


def _expired(sent_on, unit: str) -> bool:
	limit = frappe.utils.add_to_date(frappe.utils.get_datetime(sent_on), hours=expiry_hours(unit))
	return frappe.utils.now_datetime() >= limit


def is_blocked(contact: str) -> bool:
	"""True while the number that denied (or ignored) the prompt is still the Contact's
	number. Editing the number, or clearing the denial, lifts it."""
	denied_number, denied_on = frappe.db.get_value(
		"Contact", contact, ["verification_denied_number", "verification_denied_on"]
	) or (None, None)
	if not denied_on:
		return False
	return normalize_phone(denied_number or "") == normalize_phone(frappe.db.get_value("Contact", contact, "mobile_no") or "")


def clear_block(contact: str):
	"""Office action: lift the block (after correcting the record)."""
	frappe.db.set_value(
		"Contact", contact,
		{"verification_denied_on": None, "verification_denied_number": None, "verification_block_reason": None},
	)


def _block_contact(contact: str, reason: str):
	frappe.db.set_value(
		"Contact", contact,
		{
			"verification_denied_on": frappe.utils.now_datetime(),
			"verification_denied_number": frappe.db.get_value("Contact", contact, "mobile_no"),
			"verification_block_reason": reason,
			"whatsapp_optin_number": None, "whatsapp_opted_in_on": None, "owner_prompt_sent_on": None,
		},
	)


def _block(row: dict, reason: str):
	_block_contact(row.contact, reason)
	frappe.db.set_value("Unit Occupant", row.name, "verification_prompt_sent_on", None)


OFFICE_ROLES = {"Estate Office", "Estate Manager", "Estate President", "System Manager"}


@frappe.whitelist()
def office_unblock_number(unit_occupant: str = None, contact: str = None):
	"""Estate Office / Estate Manager: lift the block after a NO or no reply. Sends nothing: the
	person's next message gets the prompt."""
	if frappe.session.user != "Administrator" and not (OFFICE_ROLES & set(frappe.get_roles())):
		frappe.throw("Only the estate office can do this", frappe.PermissionError)
	now = frappe.utils.now_datetime()
	if unit_occupant:
		row = frappe.db.get_value("Unit Occupant", unit_occupant, ["name", "parent as unit", "contact"], as_dict=True)
		if not row:
			frappe.throw("Occupant not found")
		contact = row.contact
		frappe.db.set_value("Unit Occupant", row.name, {
			"verification_prompt_count": 0, "verification_alert_sent": 0, "verification_prompt_sent_on": None,
			"verification_resent_by": frappe.session.user, "verification_resent_on": now,
		})
		frappe.get_doc("Unit", row.unit).add_comment("Info", f"{frappe.session.user} unblocked the number of {frappe.db.get_value('Contact', contact, 'full_name')}.")
	if not contact or not frappe.db.exists("Contact", contact):
		frappe.throw("Contact not found")
	clear_block(contact)
	frappe.db.set_value("Contact", contact, {"owner_prompt_sent_on": None, "owner_prompt_count": 0})
	frappe.get_doc("Contact", contact).add_comment("Info", f"{frappe.session.user} unblocked this number. Nothing was sent.")
	return {"status": optin.status_of(contact)}


def _owner_prompt(owner):
	from estate_ops.whatsapp import prompts

	name = frappe.db.get_value("Contact", owner.contact, "full_name") or "this owner"
	return prompts.ButtonPrompt(prompts.owner_confirmation(name, [unit_address(u) if frappe.db.exists("Unit", u) else u for u in owner.units]))


def handle_unconfirmed_owner(owner, message_body: str):
	"""An owner on record who has not confirmed: the same YES / NO flow as an occupant."""
	if is_blocked(owner.contact):
		return [commands.UNREGISTERED_REPLY]
	reply = (message_body or "").strip().upper()
	if reply == "YES":
		optin.record_opt_in(owner.contact)
		frappe.db.commit()
		return [catch_up(owner.contact, owner.customers)]
	if reply == "NO":
		_block_contact(owner.contact, "Replied NO")
		_alert_office_owner(owner, "the person at this number replied NO to 'Are you ...?'")
		return [NO_REPLY_ACK]
	state = frappe.db.get_value("Contact", owner.contact, ["owner_prompt_sent_on", "owner_prompt_count"], as_dict=True)
	unit = owner.units[0] if owner.units else None
	if state.owner_prompt_sent_on and not _expired(state.owner_prompt_sent_on, unit):
		return [_owner_prompt(owner)]
	if (state.owner_prompt_count or 0) >= MAX_PROMPTS:
		_block_contact(owner.contact, f"No reply after {MAX_PROMPTS} prompts")
		_alert_office_owner(owner, f"no YES/NO reply after {MAX_PROMPTS} verification prompts")
		return [commands.UNREGISTERED_REPLY]
	frappe.db.set_value("Contact", owner.contact, {"owner_prompt_sent_on": frappe.utils.now_datetime(), "owner_prompt_count": (state.owner_prompt_count or 0) + 1})
	frappe.db.commit()
	return [_owner_prompt(owner)]


def catch_up(contact: str, customers) -> str:
	"""The reply after YES: what is owed now, a Pay link, and how to go on."""
	from estate_ops.billing import transfers
	from estate_ops.portal import paylink
	from estate_ops.utils.money import naira

	lines = ["Thank you. Your number is confirmed."]
	for customer in customers:
		owed = (frappe.db.sql("select sum(outstanding_amount) from `tabSales Invoice` where customer = %s and docstatus = 1", customer)[0][0] or 0) + transfers.owed_by_journal(customer)
		if owed > 0:
			lines.append(f"Your current balance is {naira(owed)}. Pay now: {paylink.pay_url(customer)}")
	lines.append("Send HELP to see what you can do.")
	return "\n".join(lines)


def _prompt_text(row: dict):
	"""The number-confirmation prompt (same wording as the template), sent as an interactive message with
	YES / NO buttons: this runs when the person has just messaged us, so we are inside the 24-hour window."""
	from estate_ops.whatsapp import prompts

	return prompts.ButtonPrompt(prompts.confirmation_text(row))


def _send_prompt(row: dict):
	count = frappe.db.get_value("Unit Occupant", row.name, "verification_prompt_count") or 0
	frappe.db.set_value(
		"Unit Occupant",
		row.name,
		{
			"verification_prompt_sent_on": frappe.utils.now_datetime(),
			"verification_alert_sent": 0,
			"verification_prompt_count": count + 1,
		},
	)
	frappe.db.commit()
	return [_prompt_text(row)]


def _confirm(row: dict):
	"""YES: mark verified (Unit.validate() stamps the timestamp and
	on_update() creates the portal user — see unit.py /
	portal/website_users.py, both already wired for whatsapp_verified),
	clear the pending-prompt bookkeeping, then hand back the HELP menu."""
	unit = frappe.get_doc("Unit", row.unit)
	for occupant in unit.occupants:
		if occupant.name == row.name:
			occupant.whatsapp_verified = 1
			occupant.verification_prompt_sent_on = None
			occupant.verification_alert_sent = 0
			occupant.verification_prompt_count = 0
			break
	unit.save(ignore_permissions=True)
	optin.record_opt_in(row.contact)
	frappe.db.commit()

	# Household and Staff are never billed; an occupant who also owns property gets that balance too.
	billed = [row.customer] if row.role in ("Primary Resident", "Deputy") or row.is_primary else []
	owner = owner_record(row.contact)
	return [catch_up(row.contact, list(dict.fromkeys(billed + (owner.customers if owner else []))))]


def _deny(row: dict):
	"""NO: delete nothing. The Contact, number and occupancy stay; the occupant stays
	unverified (no codes, billing or portal). Record the denial on the Contact, raise an
	Issue and email the office, and answer neutrally. No new number is asked for here:
	a corrected number only arrives through the office."""
	_block(row, "Replied NO")
	_alert_office(row, reason="the person at this number replied NO to 'Are you ...?'")
	return [NO_REPLY_ACK]


def _flag_no_reply(row: dict):
	if frappe.db.get_value("Unit Occupant", row.name, "verification_alert_sent"):
		return
	_block(row, f"No reply after {MAX_PROMPTS} prompts")
	_alert_office(row, reason=f"no YES/NO reply after {MAX_PROMPTS} verification prompts")


def check_verification_timeouts():
	"""Hourly job (hooks.py): a prompt left unanswered past the configured hours lapses
	(the next message from that number sends it again). Once MAX_PROMPTS prompts have
	all gone unanswered, flag the number to the estate office, once."""
	rows = frappe.db.sql(
		"""
		select uo.name, uo.parent as unit, uo.contact, uo.customer, uo.verification_prompt_sent_on as sent_on
		from `tabUnit Occupant` uo
		where uo.whatsapp_verified = 0
			and uo.verification_prompt_sent_on is not null
			and uo.verification_alert_sent = 0
			and uo.verification_prompt_count >= %(max)s
		""",
		{"max": MAX_PROMPTS},
		as_dict=True,
	)
	for row in rows:
		if _expired(row.sent_on, row.unit):
			_flag_no_reply(row)
	for name in frappe.get_all("Contact", filters={"owner_prompt_count": [">=", MAX_PROMPTS]}, pluck="name"):
		owner, sent_on = owner_record(name), frappe.db.get_value("Contact", name, "owner_prompt_sent_on")
		if owner and sent_on and not is_blocked(name) and _expired(sent_on, owner.units[0]):
			_block_contact(name, f"No reply after {MAX_PROMPTS} prompts")
			_alert_office_owner(owner, f"no YES/NO reply after {MAX_PROMPTS} verification prompts")


def _alert_office(row: dict, reason: str):
	contact_doc = frappe.get_cached_doc("Contact", row.contact)
	description = "\n".join(
		[
			f"Unit: {row.unit}",
			f"Number: {frappe.db.get_value('Contact', row.contact, 'mobile_no') or ''}",
			f"Contact on file: {contact_doc.first_name or ''} {contact_doc.last_name or ''} ({row.contact})",
			f"Customer on file: {row.customer}",
			f"Reason: {reason}",
			"Please check this Unit Occupant record and either correct it or verify the resident manually.",
		]
	)
	issue = frappe.get_doc(
		{
			"doctype": "Issue",
			"customer": row.customer,
			"contact": row.contact,
			"subject": f"Unverified WhatsApp number needs review - Unit {row.unit}",
			"description": description,
			"priority": "High",
		}
	).insert(ignore_permissions=True)

	support_email = frappe.conf.get("estate_ops_support_email") or OFFICE_FALLBACK_EMAIL
	if support_email:
		frappe.sendmail(
			recipients=[support_email],
			subject=f"Unverified resident record: Unit {row.unit} ({issue.name})",
			message=f"<p>{frappe.utils.escape_html(description).replace(chr(10), '<br>')}</p>",
		)

	frappe.db.set_value("Unit Occupant", row.name, "verification_alert_sent", 1)
	frappe.db.commit()
	return issue.name


def _alert_office_owner(owner, reason: str):
	name = frappe.db.get_value("Contact", owner.contact, "full_name")
	description = "\n".join([
		f"Owner of: {', '.join(owner.units)}",
		f"Number: {frappe.db.get_value('Contact', owner.contact, 'mobile_no') or ''}",
		f"Contact on file: {name} ({owner.contact})",
		f"Reason: {reason}",
		"Please check the owner contact and correct it, or unblock the number.",
	])
	issue = frappe.get_doc({
		"doctype": "Issue", "customer": owner.customer, "contact": owner.contact,
		"subject": f"Unverified WhatsApp number needs review - owner {name}"[:140], "description": description, "priority": "High",
	}).insert(ignore_permissions=True)
	support_email = frappe.conf.get("estate_ops_support_email") or OFFICE_FALLBACK_EMAIL
	frappe.sendmail(recipients=[support_email], subject=f"Unverified owner record: {name} ({issue.name})",
		message=f"<p>{frappe.utils.escape_html(description).replace(chr(10), '<br>')}</p>")
	frappe.db.commit()
	return issue.name


def _company_name_for_unit(unit_name: str) -> str:
	company = frappe.db.get_value("Unit", unit_name, "company")
	return (company and frappe.db.get_value("Company", company, "company_name")) or "the estate"


def _skip_number_events() -> bool:
	"""Patches, migrate and install leave records alone. A Data Import does not: a number it
	changes loses the verified mark like one changed in the desk."""
	flags = frappe.flags
	return bool(flags.get("in_patch") or flags.get("in_migrate") or flags.get("in_install"))


def on_contact_update(doc, method=None):
	"""Contact on_update: when the mobile number really changes, the person at the NEW number is
	unverified and not opted in until they message the estate and confirm. Sends nothing."""
	if _skip_number_events():
		return
	before = doc.get_doc_before_save()
	if not before:  # an insert (loader, onboarding): nothing to unmark
		return
	new = normalize_phone(doc.get("mobile_no") or "")
	if new == normalize_phone(before.get("mobile_no") or ""):
		return
	frappe.db.set_value("Contact", doc.name, dict(optin.RESET), update_modified=False)
	today_ = frappe.utils.today()
	for name in frappe.db.sql_list(
		"""select name from `tabUnit Occupant` where parenttype = 'Unit' and contact = %s
			and (active_from is null or active_from <= %s) and (active_to is null or active_to >= %s)""",
		(doc.name, today_, today_),
	):
		frappe.db.set_value("Unit Occupant", name, {
			"whatsapp_verified": 0, "whatsapp_verified_on": None,
			"verification_prompt_sent_on": None, "verification_prompt_count": 0, "verification_alert_sent": 0,
		})
	if not is_blocked(doc.name):  # a new number that already replied NO stays blocked until the office lifts it
		clear_block(doc.name)
