"""Escalation to the landlord (spec section 5): when a unit's account becomes
SUSPENDED, tell the Unit's owner (owners are recorded per Unit). On by default (Estate Settings >
escalate_suspended_to_owner). The message carries no amounts and no personal
details: only the unit.
"""

import frappe

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.utils.account_status import get_customer_account_status

MESSAGE = "The account for {unit} in your property is overdue"


def notify_owners_of_suspensions():
	"""Daily. Each suspension is reported once; the marker is cleared when the
	account recovers, so a later suspension is reported again."""
	for unit in frappe.get_all(
		"Unit", filters={"occupant": ["is", "set"]}, fields=["name", "company", "building", "occupant", "owner_occupied", "suspension_notified_on"]
	):
		suspended = get_customer_account_status(unit.occupant, unit.name)["status"] == "Suspended"
		if not suspended:
			if unit.suspension_notified_on:
				frappe.db.set_value("Unit", unit.name, "suspension_notified_on", None)
			continue
		if unit.suspension_notified_on or unit.owner_occupied or not get_setting(unit.company, "escalate_suspended_to_owner"):
			continue
		if any(_tell(unit.name)):  # sent, or held for good: either way it is not sent later (spec 9a)
			frappe.db.set_value("Unit", unit.name, "suspension_notified_on", frappe.utils.today())
	frappe.db.commit()


def notify_owner(unit_name: str) -> bool:
	"""Tell the owner now. True if a message actually went out."""
	return _tell(unit_name)[0]


def _tell(unit_name: str) -> tuple:
	"""WhatsApp template to the Building owner, falling back to email (real addresses
	only). Obeys the master switch. Returns (sent, held): held means it is not to be sent later."""
	from estate_ops.whatsapp import notify

	from estate_ops.utils.address import unit_address

	from estate_ops.utils.ownership import effective_owner

	unit = frappe.db.get_value("Unit", unit_name, ["company"], as_dict=True)
	owner_contact = effective_owner(unit_name)[1]
	if not owner_contact:
		return False, False
	address = unit_address(unit_name)
	text = MESSAGE.format(unit=address)
	result = notify.send(
		"landlord_escalation", unit.company, owner_contact, [address],
		subject="Overdue account notice", email_body=f"<p>{frappe.utils.escape_html(text)}.</p>",
		reference=("Unit", f"{unit_name}:{frappe.utils.today()}"),
	)
	from estate_ops.whatsapp import optin

	channels = (result["whatsapp"], result["email"])
	sent = "sent" in channels
	return sent, not sent and ("suppressed" in channels or not optin.is_opted_in(owner_contact))
