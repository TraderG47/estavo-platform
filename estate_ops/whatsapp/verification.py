import frappe

from estate_ops.whatsapp import commands
from estate_ops.utils.address import unit_address
from estate_ops.whatsapp.contacts import normalize_phone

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


def _block(row: dict, reason: str):
	frappe.db.set_value(
		"Contact", row.contact,
		{
			"verification_denied_on": frappe.utils.now_datetime(),
			"verification_denied_number": frappe.db.get_value("Contact", row.contact, "mobile_no"),
			"verification_block_reason": reason,
		},
	)
	frappe.db.set_value("Unit Occupant", row.name, "verification_prompt_sent_on", None)


OFFICE_ROLES = {"Estate Office", "Estate Manager", "Estate President", "System Manager"}


@frappe.whitelist()
def office_resend_verification(unit_occupant: str):
	"""Estate Office / Estate Manager, after correcting a record: lift the block, reset the
	counters and send a fresh prompt to the Contact's (new) number. Records who pressed it."""
	if frappe.session.user != "Administrator" and not (OFFICE_ROLES & set(frappe.get_roles())):
		frappe.throw("Only the estate office can do this", frappe.PermissionError)
	row = frappe.db.get_value("Unit Occupant", unit_occupant, ["name", "parent as unit", "contact", "customer"], as_dict=True)
	if not row:
		frappe.throw("Occupant not found")
	if frappe.db.get_value("Unit Occupant", unit_occupant, "whatsapp_verified"):
		frappe.throw("This person is already verified")
	clear_block(row.contact)
	now = frappe.utils.now_datetime()
	frappe.db.set_value(
		"Unit Occupant", row.name,
		{
			"verification_prompt_count": 1, "verification_alert_sent": 0, "verification_prompt_sent_on": now,
			"verification_resent_by": frappe.session.user, "verification_resent_on": now,
		},
	)
	frappe.get_doc("Unit", row.unit).add_comment(
		"Info", f"{frappe.session.user} sent a fresh WhatsApp verification to {frappe.db.get_value('Contact', row.contact, 'full_name')} ({frappe.db.get_value('Contact', row.contact, 'mobile_no')})."
	)
	from estate_ops.whatsapp.notify import send_verification_prompt

	return send_verification_prompt(row, auto=False)  # a person pressed the button: not held by the master switch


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
	frappe.db.commit()

	return commands.handle_help(row.contact, row.customer, "")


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


def _company_name_for_unit(unit_name: str) -> str:
	company = frappe.db.get_value("Unit", unit_name, "company")
	return (company and frappe.db.get_value("Company", company, "company_name")) or "the estate"


def _skip_number_events() -> bool:
	"""Patches, migrate, install and imports must never message residents."""
	flags = frappe.flags
	return bool(flags.get("in_patch") or flags.get("in_migrate") or flags.get("in_install") or flags.get("in_import"))


def on_contact_update(doc, method=None):
	"""Contact on_update: when the mobile number really changes, the person at the NEW number is
	unverified until they confirm. Marks the Contact's active occupancies unverified, ends any pending
	prompt (and denial block) tied to the old number, and sends one confirmation prompt to the new one.
	A plain insert, a same-number save, patches, migrate, install and imports send nothing."""
	if _skip_number_events():
		return
	before = doc.get_doc_before_save()
	if not before:  # an insert (loader, onboarding): onboarding sends its own prompt
		return
	new = normalize_phone(doc.get("mobile_no") or "")
	if not new or new == normalize_phone(before.get("mobile_no") or ""):
		return
	today_ = frappe.utils.today()
	rows = frappe.db.sql(
		"""select name, parent as unit, contact, customer from `tabUnit Occupant`
		where parenttype = 'Unit' and contact = %s
			and (active_from is null or active_from <= %s) and (active_to is null or active_to >= %s)""",
		(doc.name, today_, today_), as_dict=True,
	)
	if not rows:
		return
	for row in rows:
		frappe.db.set_value("Unit Occupant", row.name, {
			"whatsapp_verified": 0, "whatsapp_verified_on": None,
			"verification_prompt_sent_on": None, "verification_prompt_count": 0, "verification_alert_sent": 0,
		})
	if is_blocked(doc.name):  # the new number is one that already denied: only the office can lift that
		return
	clear_block(doc.name)  # any other denial belonged to the old number
	prompt_unverified_occupancy(rows[0])


def prompt_unverified_occupancy(row):
	"""Send the number-confirmation prompt for one occupancy and record it as prompt 1.
	Not held by the notifications master switch; outside the 24 h window it goes as the template."""
	from estate_ops.whatsapp.notify import send_verification_prompt

	result = send_verification_prompt(row, auto=True)
	if result.get("whatsapp") == "sent":
		frappe.db.set_value("Unit Occupant", row.name, {
			"verification_prompt_sent_on": frappe.utils.now_datetime(), "verification_prompt_count": 1, "verification_alert_sent": 0,
		})
	return result
