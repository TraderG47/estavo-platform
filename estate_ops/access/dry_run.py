"""Run a WhatsApp command as a given resident WITHOUT sending anything over
WhatsApp, for testing with fake numbers:

    bench --site <site> execute estate_ops.access.dry_run.say --kwargs "{'phone': '08000000002', 'text': 'CODE John 6h'}"

Resolves the sender exactly like the webhook does (active, verified occupant)
and prints the reply that would have been sent. State changes (new codes,
ADD/REMOVE) are real.
"""

import frappe

from estate_ops.whatsapp import optin
from estate_ops.whatsapp import commands, verification
from estate_ops.whatsapp.contacts import resolve_active_occupant_row


def say(phone: str, text: str):
	row = resolve_active_occupant_row(phone)
	if not row:
		replies = [commands.UNREGISTERED_REPLY]
	elif not row.whatsapp_verified or not optin.is_opted_in(row.contact):
		replies = verification.handle_unverified_message(row, text)
	else:
		_label, replies = commands.dispatch(row.contact, row.customer, text)
	frappe.db.commit()
	for part in replies:
		print("REPLY>", part if isinstance(part, str) else f"[PDF {part[2]}]")
	return replies
