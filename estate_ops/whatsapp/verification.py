import frappe

from estate_ops.whatsapp import commands
from estate_ops.whatsapp.ratelimit import check_rate_limit

MAX_PROMPTS_PER_DAY = 3

NO_REPLY_ACK = "Thanks for letting us know — we've flagged this for the estate office to check."


def handle_unverified_message(row: dict, message_body: str):
	"""Entry point for a message from a currently-active but not-yet-
	whatsapp_verified occupant. Returns reply_parts (same shape commands.py
	uses). Never reveals any account data — only YES/NO on the prompt."""
	reply = (message_body or "").strip().upper()

	if reply == "YES":
		return _confirm(row)
	if reply == "NO":
		return _deny(row)

	# Any other message (including the very first contact) needs a fresh
	# prompt — capped at MAX_PROMPTS_PER_DAY so a confused or malicious
	# number can't make us re-prompt indefinitely.
	if not check_rate_limit(f"verify_prompt:{row.contact}", limit=MAX_PROMPTS_PER_DAY, window_seconds=86400):
		return [commands.UNREGISTERED_REPLY]
	return _send_prompt(row)


def _send_prompt(row: dict):
	first_name = frappe.db.get_value("Contact", row.contact, "first_name") or "there"
	company_name = _company_name_for_unit(row.unit)

	frappe.db.set_value(
		"Unit Occupant",
		row.name,
		{"verification_prompt_sent_on": frappe.utils.now_datetime(), "verification_alert_sent": 0},
	)
	frappe.db.commit()

	text = (
		f"Welcome to {company_name}. Are you {first_name} of {row.unit}? "
		"Reply YES to confirm or NO if this is wrong."
	)
	return [text]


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
			break
	unit.save(ignore_permissions=True)
	frappe.db.commit()

	return commands.handle_help(row.contact, row.customer, "")


def _deny(row: dict):
	"""NO: this prompt cycle is answered (just negatively) — clear the
	pending-prompt bookkeeping so the 24h timeout job leaves it alone, and
	alert the office immediately rather than waiting for that job."""
	unit = frappe.get_doc("Unit", row.unit)
	for occupant in unit.occupants:
		if occupant.name == row.name:
			occupant.verification_prompt_sent_on = None
			break
	unit.save(ignore_permissions=True)
	frappe.db.commit()

	_alert_office(row, reason="the resident replied NO to the self-verification prompt")
	return [NO_REPLY_ACK]


def check_verification_timeouts():
	"""Hourly scheduled job (see hooks.py): alerts the estate office for
	any self-verification prompt that's gone 24+ hours with no YES/NO
	reply. verification_alert_sent stops this firing more than once per
	pending prompt; sending a fresh prompt later clears that flag, so a
	new cycle can be alerted on again if it also times out."""
	cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-24)
	rows = frappe.db.sql(
		"""
		select uo.name, uo.parent as unit, uo.contact, uo.customer
		from `tabUnit Occupant` uo
		where uo.whatsapp_verified = 0
			and uo.verification_prompt_sent_on is not null
			and uo.verification_prompt_sent_on < %(cutoff)s
			and uo.verification_alert_sent = 0
		""",
		{"cutoff": cutoff},
		as_dict=True,
	)
	for row in rows:
		_alert_office(row, reason="no YES/NO reply within 24 hours of the self-verification prompt")


def _alert_office(row: dict, reason: str):
	contact_doc = frappe.get_cached_doc("Contact", row.contact)
	description = "\n".join(
		[
			f"Unit: {row.unit}",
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

	support_email = frappe.conf.get("estate_ops_support_email")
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
