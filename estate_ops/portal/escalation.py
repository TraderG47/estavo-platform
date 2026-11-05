"""Escalation to the landlord (spec section 5): when a unit's account becomes
SUSPENDED, tell the Building owner. On by default (Estate Settings >
escalate_suspended_to_owner). The message carries no amounts and no personal
details: only the unit.
"""

import frappe

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.utils.account_status import get_customer_account_status
from estate_ops.whatsapp import client

MESSAGE = "The account for {unit} in your property is overdue"


def notify_owners_of_suspensions():
	"""Daily. Each suspension is reported once; the marker is cleared when the
	account recovers, so a later suspension is reported again."""
	for unit in frappe.get_all(
		"Unit", filters={"occupant": ["is", "set"]}, fields=["name", "company", "building", "occupant", "owner_occupied", "suspension_notified_on"]
	):
		suspended = get_customer_account_status(unit.occupant)["status"] == "Suspended"
		if not suspended:
			if unit.suspension_notified_on:
				frappe.db.set_value("Unit", unit.name, "suspension_notified_on", None)
			continue
		if unit.suspension_notified_on or unit.owner_occupied or not get_setting(unit.company, "escalate_suspended_to_owner"):
			continue
		if notify_owner(unit.name):
			frappe.db.set_value("Unit", unit.name, "suspension_notified_on", frappe.utils.today())
	frappe.db.commit()


def notify_owner(unit_name: str) -> bool:
	"""Email and/or an approved WhatsApp template to the Building owner. Returns
	True if at least one channel was used."""
	unit = frappe.db.get_value("Unit", unit_name, ["company", "building"], as_dict=True)
	owner_contact = frappe.db.get_value("Building", unit.building, "owner_contact")
	if not owner_contact:
		return False
	email, mobile = frappe.db.get_value("Contact", owner_contact, ["email_id", "mobile_no"])
	text = MESSAGE.format(unit=unit_name)
	sent = False

	if email:  # email_filter drops placeholder (@residents.invalid) addresses
		from estate_ops.email_filter import is_placeholder_email

		if not is_placeholder_email(email):
			frappe.sendmail(recipients=[email], subject="Overdue account notice", message=f"<p>{frappe.utils.escape_html(text)}.</p>")
			sent = True

	template = get_setting(unit.company, "owner_escalation_template")
	if template and mobile:
		try:
			client.send_template_message(_wa_id(mobile), template, [unit_name])
			sent = True
		except Exception:
			frappe.log_error(title="Owner escalation: WhatsApp template not delivered", message=unit_name)
	return sent


def _wa_id(mobile: str) -> str:
	digits = "".join(ch for ch in mobile if ch.isdigit())
	return "234" + digits[1:] if len(digits) == 11 and digits.startswith("0") else digits
