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
		if notify_owner(unit.name):
			frappe.db.set_value("Unit", unit.name, "suspension_notified_on", frappe.utils.today())
	frappe.db.commit()


def notify_owner(unit_name: str) -> bool:
	"""WhatsApp template to the Building owner, falling back to email (real addresses
	only). Obeys the master switch. Returns True if a message actually went out."""
	from estate_ops.whatsapp import notify

	from estate_ops.utils.address import unit_address

	unit = frappe.db.get_value("Unit", unit_name, ["company", "owner_contact"], as_dict=True)
	owner_contact = unit.owner_contact
	if not owner_contact:
		return False
	address = unit_address(unit_name)
	text = MESSAGE.format(unit=address)
	result = notify.send(
		"landlord_escalation", unit.company, owner_contact, [address],
		subject="Overdue account notice", email_body=f"<p>{frappe.utils.escape_html(text)}.</p>",
		reference=("Unit", f"{unit_name}:{frappe.utils.today()}"),
	)
	return "sent" in (result["whatsapp"], result["email"])
