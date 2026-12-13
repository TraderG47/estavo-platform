"""Opt-in: WhatsApp goes only to a number that has messaged the estate AND confirmed with YES.

The record is on the Contact, for one number: a changed number stops counting by itself. It never
comes from the WhatsApp Message Log at send time (that log is purged). The only thing that may be
sent to a number that has not opted in is a reply to its own message (client.py, reply=True).
"""

import frappe

from estate_ops.whatsapp.contacts import normalize_phone

NOT_OPTED_IN = "Not sent: number has not opted in"
FIELDS = ("whatsapp_messaged_number", "whatsapp_messaged_on", "whatsapp_optin_number", "whatsapp_opted_in_on")
RESET = {
	**{field: None for field in FIELDS},
	"owner_prompt_sent_on": None, "owner_prompt_count": 0,
}


class NotOptedIn(Exception):
	pass


def _number(contact) -> str:
	return normalize_phone(frappe.db.get_value("Contact", contact, "mobile_no") or "")


def opted_in_values(row) -> bool:
	"""The rule, on a Contact row: opted in for the current number, and that number has not said NO."""
	number = normalize_phone(row.mobile_no or "")
	if not number or row.whatsapp_optin_number != number:
		return False
	return not (row.verification_denied_on and normalize_phone(row.verification_denied_number or "") == number)


def is_opted_in(contact) -> bool:
	if not contact:
		return False
	row = frappe.db.get_value("Contact", contact, ["mobile_no", "whatsapp_optin_number", "verification_denied_on", "verification_denied_number"], as_dict=True)
	return bool(row) and opted_in_values(row)


def may_send(number) -> bool:
	"""True if an estate-started message may go to this number."""
	target = normalize_phone(number or "")
	if not target:
		return False
	names = frappe.get_all("Contact", filters={"whatsapp_optin_number": target}, fields=["name", "estate_resident_status"])
	return any(c.estate_resident_status != "Former Resident" and is_opted_in(c.name) for c in names)


def has_messaged(contact) -> bool:
	number = _number(contact)
	return bool(number) and frappe.db.get_value("Contact", contact, "whatsapp_messaged_number") == number


def record_inbound(wa_number) -> None:
	"""An inbound message: note on every current Contact with this number that it has messaged."""
	target = normalize_phone(wa_number or "")
	if len(target) < 10:
		return
	for name in frappe.get_all("Contact", filters=[["mobile_no", "like", f"%{target}"]], pluck="name"):
		if _number(name) == target and not has_messaged(name):
			frappe.db.set_value("Contact", name, {"whatsapp_messaged_number": target, "whatsapp_messaged_on": frappe.utils.now_datetime()}, update_modified=False)


def record_opt_in(contact) -> None:
	"""The person at the Contact's current number confirmed with YES."""
	number = _number(contact)
	if not number:
		return
	now = frappe.utils.now_datetime()
	values = {"whatsapp_optin_number": number, "whatsapp_opted_in_on": now, "owner_prompt_sent_on": None, "owner_prompt_count": 0}
	if not has_messaged(contact):
		values.update(whatsapp_messaged_number=number, whatsapp_messaged_on=now)
	frappe.db.set_value("Contact", contact, values, update_modified=False)


def status_of(contact) -> str:
	from estate_ops.whatsapp.verification import is_blocked

	if not contact:
		return ""
	if is_blocked(contact):
		return "Blocked"
	if is_opted_in(contact):
		return "Opted in"
	return "Messaged, not confirmed" if has_messaged(contact) else "Waiting for the person to message the estate"
