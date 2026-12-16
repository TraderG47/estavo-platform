"""The message board on the portal: the logged-in Notices page and the personal /n/ link. A person sees only what was
addressed to them; a token opens one notice and never makes a session (spec addendum §3)."""

import frappe
from frappe.utils import cint, now_datetime

from estate_ops.announcements import links, service
from estate_ops.whatsapp.ratelimit import check_rate_limit

EXPIRED, WITHDRAWN = "This link has expired. Ask the estate office for help.", "This notice has been withdrawn."


def my_contacts(user=None) -> list:
	user = user or frappe.session.user
	if user == "Guest":
		return []
	rows = frappe.get_all("Contact", filters={"user": user}, fields=["name", "estate_resident_status"])
	return [r.name for r in rows if r.estate_resident_status != "Former Resident"]


def _mine(user=None) -> list:
	"""[(recipient row, notice)] on the board for this login, Important first then newest."""
	user = user or frappe.session.user
	contacts = my_contacts(user)
	if user == "Guest":
		return []
	rows = frappe.get_all("Announcement Recipient", filters=[["contact", "in", contacts or [""]]], fields=["name", "announcement", "first_opened", "acknowledged_on"])
	rows += frappe.get_all("Announcement Recipient", filters={"user": user}, fields=["name", "announcement", "first_opened", "acknowledged_on"])
	found = {}
	for row in rows:
		notice = frappe.get_doc("Estate Notice", row.announcement)
		if service.on_board(notice):
			found.setdefault(notice.name, (row, notice))
	return sorted(found.values(), key=lambda x: (x[1].priority == "Important", x[1].posted_on), reverse=True)


def listing(user=None) -> list:
	return [{"name": n.name, "title": n.subject, "important": n.priority == "Important", "posted_on": n.posted_on, "unread": not r.first_opened}
		for r, n in _mine(user)]


def unread(user=None) -> int:
	return sum(x["unread"] for x in listing(user))


def mark_opened(recipient: str):
	row = frappe.db.get_value("Announcement Recipient", recipient, ["first_opened", "open_count"], as_dict=True)
	now = now_datetime()
	frappe.db.set_value("Announcement Recipient", recipient, {"first_opened": row.first_opened or now, "last_opened": now, "open_count": cint(row.open_count) + 1}, update_modified=False)


def view(recipient: str, notice, token: str | None = None) -> dict:
	mark_opened(recipient)
	base = "/api/method/estate_ops.announcements.board.attachment"
	files = []
	for index, row in enumerate(notice.attachments):
		who = f"token={token}" if token else f"notice={notice.name}"
		files.append({"label": row.file.rsplit("/", 1)[-1], "url": f"{base}?{who}&index={index}"})
	return {
		"name": notice.name, "title": notice.subject, "body": notice.detail, "important": notice.priority == "Important", "posted_on": notice.posted_on,
		"files": files, "ask": cint(notice.ask_acknowledgement),
		"acknowledged_on": frappe.db.get_value("Announcement Recipient", recipient, "acknowledged_on"),
	}


def by_token(token: str | None):
	"""(state, recipient, notice). States: ok, expired, invalid, withdrawn."""
	recipient, state = links.read_token(token)
	if state != "ok":
		return state, None, None
	notice = frappe.get_doc("Estate Notice", frappe.db.get_value("Announcement Recipient", recipient, "announcement"))
	if notice.withdrawn_on:
		return "withdrawn", None, None
	if not service.on_board(notice):
		return "expired", None, None
	return "ok", recipient, notice


def own_recipient(notice_name: str, user=None):
	"""(recipient, notice) for the logged-in person, or None: the only way to a notice without its token."""
	for row, notice in _mine(user):
		if notice.name == notice_name:
			return row.name, notice
	return None


def log_refused(token: str | None):
	from estate_ops.portal import link_log

	link_log.record(f"Announcement link refused (…{(token or '')[-4:]})")


@frappe.whitelist(allow_guest=True, methods=["POST"])
def acknowledge(token: str | None = None, notice: str | None = None):
	if token:
		state, recipient, doc = by_token(token)
		if state != "ok":
			frappe.throw(EXPIRED, frappe.PermissionError)
		back = f"/n/{token}"
	else:
		found = own_recipient(notice)
		if not found:
			frappe.throw("Not permitted", frappe.PermissionError)
		recipient, doc = found
		back = f"/my-estate/notices?notice={doc.name}"
	if cint(doc.ask_acknowledgement) and not frappe.db.get_value("Announcement Recipient", recipient, "acknowledged_on"):
		frappe.db.set_value("Announcement Recipient", recipient, "acknowledged_on", now_datetime(), update_modified=False)
	frappe.db.commit()
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = back


@frappe.whitelist(allow_guest=True)
def attachment(index: int, token: str | None = None, notice: str | None = None):
	"""A notice's file, only through its token or the logged-in recipient. Never a public file address."""
	if token:
		state, recipient, doc = by_token(token)
	else:
		found = own_recipient(notice)
		recipient, doc, state = (*found, "ok") if found else (None, None, "invalid")
	if state != "ok" or not check_rate_limit(f"noticefile:{recipient}", limit=60, window_seconds=3600):
		frappe.throw("Not permitted", frappe.PermissionError)
	index = cint(index)
	if not 0 <= index < len(doc.attachments):
		frappe.throw("Not found", frappe.DoesNotExistError)
	url = doc.attachments[index].file
	name = frappe.db.get_value("File", {"file_url": url, "attached_to_doctype": "Estate Notice", "attached_to_name": doc.name}, "name")
	if not name:
		frappe.throw("Not found", frappe.DoesNotExistError)
	file = frappe.get_doc("File", name)
	frappe.response.filename = file.file_name
	frappe.response.filecontent = file.get_content()
	frappe.response.type = "download"
