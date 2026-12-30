"""Rent module: every rental message that a scheduled job can send goes through `send`, which holds it while the estate's master switch (`notifications_enabled`) is off, like every other automatic
message (spec 9a: "bulk and automated sends are held while the master switch is off; one staff or resident action on one account is not"). `automatic()` marks the daily job; a send made
by a staff or renter action outside it is never held. `test_messages.py` scans the source so a new `frappe.sendmail` in a rental module cannot skip this."""
import contextlib

import frappe


@contextlib.contextmanager
def automatic():
	"""The scheduled rent job: its messages are held while notifications are off."""
	before = frappe.flags.get("estavo_automatic_rent")
	frappe.flags.estavo_automatic_rent = True
	try:
		yield
	finally:
		frappe.flags.estavo_automatic_rent = before


def held(company: str | None) -> bool:
	from estate_ops.whatsapp import notify

	return bool(frappe.flags.get("estavo_automatic_rent")) and not notify.enabled(company)


def send(company: str | None, **kwargs) -> bool:
	"""frappe.sendmail, unless this is an automatic send and the master switch is off. True when it was sent."""
	if held(company):
		return False
	frappe.sendmail(**kwargs)
	return True
