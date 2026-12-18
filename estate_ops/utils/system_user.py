"""Named service users for writes made on a visitor's behalf, so the audit trail never just says "Guest".

* "WhatsApp Service": everything done while processing an inbound WhatsApp message.
* "Resident Link Service": writes made through a signed pay or issue link (no login).

Both are System Users with login disabled, no password, no API key and no roles: they can do nothing by themselves.
The code they run keeps its own checks and saves with ignore_permissions, exactly as it did as Guest. The resident
concerned is recorded where it always was (message log, comments, role_changed_by)."""

from contextlib import contextmanager

import frappe

WHATSAPP = "whatsapp.service@estavo.invalid"  # platform service users, the same on every site
LINK = "resident.link@estavo.invalid"
USERS = {WHATSAPP: "WhatsApp Service", LINK: "Resident Link Service"}
NOT_STAFF = ("Guest", *USERS)  # callers acting for a resident, never "a staff action"


def ensure():
	for user, full_name in USERS.items():
		if not frappe.db.exists("User", user):
			doc = frappe.get_doc({"doctype": "User", "email": user, "first_name": full_name, "user_type": "System User",
				"enabled": 0, "send_welcome_email": 0})
			doc.flags.ignore_permissions = True
			doc.flags.no_welcome_mail = True
			doc.insert()
		elif frappe.db.get_value("User", user, "enabled") or frappe.db.get_value("User", user, "api_key"):
			frappe.db.set_value("User", user, {"enabled": 0, "api_key": None})


def create_once(user: str, create):
	"""A service user that is missing is made by one request only: two webhooks arriving together used to create
	it at the same moment, and one failed. The named database lock serialises them."""
	if frappe.db.exists("User", user):
		return
	frappe.db.sql("select get_lock('estate_service_user', 60)")
	try:
		frappe.db.commit()  # a fresh read view: the other request may have made it while we waited
		if not frappe.db.exists("User", user):
			create()
			frappe.db.commit()
	finally:
		frappe.db.sql("select release_lock('estate_service_user')")


@contextmanager
def acting_as(user: str):
	"""Run the block as this service user and put the previous user back, whatever happens."""
	create_once(user, ensure)
	previous, sid = frappe.session.user, frappe.local.session.sid
	form_dict, session_data = frappe.local.form_dict, frappe.local.session.data
	frappe.set_user(user)
	frappe.local.form_dict = form_dict  # set_user empties these; the request still needs them
	try:
		yield
	finally:
		frappe.set_user(previous)
		frappe.local.session.sid = sid
		frappe.local.form_dict, frappe.local.session.data = form_dict, session_data
