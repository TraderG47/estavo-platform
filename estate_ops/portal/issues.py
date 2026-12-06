"""Issues, two-way (spec §5): the resident raises, comments, confirms or reopens on the
portal; staff reply from the desk and the resident sees it, and is told on WhatsApp.

* Every Issue of the household's Customer is listed, whether it came from WhatsApp, the
  portal or the desk.
* Internal staff notes are Comments on the Issue and are never read here: the thread is the
  report itself plus Communications (resident = Received, staff = Sent).
* Staff mark Resolved: the resident has 7 days to Confirm (Closed) or Reopen; silence closes
  it automatically after 7 days.
"""

import frappe
from frappe import _
from frappe.utils import add_days, cint, escape_html, get_datetime, now_datetime

from estate_ops.utils import system_user

CATEGORIES = ("Security", "Maintenance", "Waste/LAWMA", "Billing", "Noise/Neighbour", "Other")


def offered_categories(customer=None) -> tuple:
	"""The categories the portal offers. "Waste/LAWMA" is left out while LAWMA is switched off for the estate
	(an old report in that category still shows, and the server still accepts the value)."""
	from estate_ops.estate_ops.doctype.estate_settings.estate_settings import lawma_enabled

	company = frappe.db.get_value("Unit", {"occupant": customer}, "company") if customer else None
	company = company or (frappe.get_all("Company", pluck="name") or [None])[0]
	return CATEGORIES if lawma_enabled(company) else tuple(c for c in CATEGORIES if c != "Waste/LAWMA")
STATUS_LABEL = {"Open": "Open", "On Hold": "In progress", "Replied": "Replied", "Resolved": "Resolved", "Closed": "Closed"}
REOPEN_DAYS = 7
MAX_PHOTOS, MAX_PHOTO_BYTES = 3, 5 * 1024 * 1024
_MAGIC = ((b"\xff\xd8\xff", "jpg"), (b"\x89PNG\r\n\x1a\n", "png"), (b"RIFF", "webp"))


def label(status):
	return STATUS_LABEL.get(status, status)


def list_for(customer):
	rows = frappe.get_all(
		"Issue", filters={"customer": customer},
		fields=["name", "subject", "status", "opening_date", "modified", "estate_category", "raised_via", "resolved_on"],
		order_by="creation desc", limit_page_length=200,
	)
	for r in rows:
		r.status_label = label(r.status)
	return rows


def own_issue(name, customer):
	"""The Issue if it belongs to this household's Customer, else a permission error."""
	doc = frappe.db.get_value("Issue", name, ["name", "customer", "status", "subject", "description", "contact", "resolved_on", "creation", "estate_category", "raised_via", "modified"], as_dict=True) if name else None
	if not doc or doc.customer != customer:
		frappe.throw(_("You don't have access to this record."), frappe.PermissionError)
	return doc


def _files(doctype, name, file_url=None):
	"""Photos on this record. `file_url(file)` is how the page links each one."""
	rows = frappe.get_all("File", filters={"attached_to_doctype": doctype, "attached_to_name": name}, fields=["name", "file_name"], order_by="creation asc")
	for r in rows:
		r["url"] = (file_url or (lambda f: f"/api/method/estate_ops.portal.actions.issue_file?file={f}"))(r.name)
	return rows


def _html(text):
	return escape_html(text or "").replace("\n", "<br>")


def thread(issue, file_url=None):
	"""[{who, when, text, files}] oldest first. The report itself, then the conversation.
	Staff internal notes (Comments) are never included."""
	out = [{"who": "You", "mine": True, "when": issue.creation, "text": issue.description, "html": _html(issue.description), "files": _files("Issue", issue.name, file_url)}]
	for c in frappe.get_all(
		"Communication",
		filters={"reference_doctype": "Issue", "reference_name": issue.name, "communication_type": "Communication"},
		fields=["name", "creation", "content", "sent_or_received"], order_by="creation asc",
	):
		mine = c.sent_or_received == "Received"
		text = frappe.utils.strip_html(c.content or "").strip()
		out.append({"who": "You" if mine else "Estate office", "mine": mine, "when": c.creation, "text": text, "html": _html(text), "files": _files("Communication", c.name, file_url)})
	return out


def can_reopen(issue) -> bool:
	if issue.status != "Resolved":
		return False
	since = get_datetime(issue.resolved_on or issue.modified)
	return get_datetime(now_datetime()) <= get_datetime(add_days(since, REOPEN_DAYS))


# -- uploads ----------------------------------------------------------------------------------


def read_photos(files) -> list:
	"""[(filename, bytes)] from the uploaded files, at most 3 genuine images of at most 5 MB."""
	photos = []
	for f in files or []:
		if not getattr(f, "filename", None):
			continue
		data = f.read()
		if not data:
			continue
		if len(data) > MAX_PHOTO_BYTES:
			frappe.throw(_("Each photo must be 5 MB or smaller."))
		if not (any(data.startswith(m) for m, _x in _MAGIC) or data[4:8] == b"ftyp"):
			frappe.throw(_("Only photos (JPG, PNG, WebP or HEIC) can be attached."))
		photos.append((frappe.scrub(f.filename.rsplit(".", 1)[0])[:60] + "." + f.filename.rsplit(".", 1)[-1].lower()[:5], data))
	if len(photos) > MAX_PHOTOS:
		frappe.throw(_("You can attach up to 3 photos."))
	return photos


def attach(doctype, name, photos):
	for filename, data in photos:
		frappe.get_doc(
			{"doctype": "File", "file_name": filename, "attached_to_doctype": doctype, "attached_to_name": name, "content": data, "is_private": 1}
		).insert(ignore_permissions=True)


# -- resident actions -------------------------------------------------------------------------


def raise_issue(contact, customer, category, subject, description, files=None):
	from estate_ops.whatsapp.commands import create_issue

	subject, description = (subject or "").strip(), (description or "").strip()
	if category not in CATEGORIES:
		frappe.throw(_("Please choose a category."))
	if not subject or not description:
		frappe.throw(_("Please give a subject and a description."))
	photos = read_photos(files)
	issue = create_issue(customer, contact, subject, description, via="Portal", category=category)
	attach("Issue", issue.name, photos)
	frappe.db.commit()
	return issue


def add_comment(name, contact, customer, text, files=None):
	issue = own_issue(name, customer)
	text = (text or "").strip()
	photos = read_photos(files)
	if not text and not photos:
		frappe.throw(_("Please write a comment or attach a photo."))
	if issue.status == "Closed":
		frappe.throw(_("This issue is closed. Please raise a new one."))
	comm = _resident_communication(issue, contact, text or "(photo attached)")
	attach("Communication", comm.name, photos)
	if issue.status in ("Replied", "On Hold"):
		frappe.db.set_value("Issue", issue.name, "status", "Open")
	frappe.db.commit()
	return comm


def _resident_communication(issue, contact, text):
	full_name, email = frappe.db.get_value("Contact", contact, ["full_name", "email_id"]) or (contact, None)
	return frappe.get_doc(
		{
			"doctype": "Communication", "communication_type": "Communication", "communication_medium": "Other",
			"sent_or_received": "Received", "reference_doctype": "Issue", "reference_name": issue.name,
			"subject": f"Re: {issue.subject}"[:140], "content": escape_html(text).replace("\n", "<br>"),
			"sender": email or frappe.session.user, "sender_full_name": full_name,
		}
	).insert(ignore_permissions=True)


def confirm(name, customer, by_label):
	issue = own_issue(name, customer)
	if issue.status != "Resolved":
		frappe.throw(_("Only a resolved issue can be confirmed."))
	frappe.db.set_value("Issue", name, "status", "Closed")
	_note(name, f"Resident confirmed the fix ({by_label}) on the portal.")
	frappe.db.commit()


def reopen(name, contact, customer, comment, by_label):
	issue = own_issue(name, customer)
	comment = (comment or "").strip()
	if not comment:
		frappe.throw(_("Please say what is still wrong."))
	if not can_reopen(issue):
		frappe.throw(_("This issue can only be reopened within 7 days of being resolved. Please raise a new one."))
	_resident_communication(issue, contact, f"Reopened: {comment}")
	frappe.db.set_value("Issue", name, {"status": "Open", "resolved_on": None})
	_note(name, f"Reopened by the resident ({by_label}).")
	frappe.db.commit()


def _note(name, text):
	frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": "Issue", "reference_name": name, "content": text}).insert(ignore_permissions=True)


# -- hooks ------------------------------------------------------------------------------------


def stamp_resolved(doc, method=None):
	"""Issue.validate: remember when staff marked it Resolved (starts the 7-day window)."""
	if doc.status == "Resolved" and not doc.get("resolved_on"):
		doc.resolved_on = now_datetime()
	elif doc.status != "Resolved" and doc.get("resolved_on"):
		doc.resolved_on = None


def default_raised_via(doc, method=None):
	if frappe.session.user in system_user.NOT_STAFF:
		doc.raised_by = "Guest"  # never a service address: a staff reply must not be mailed to it
	if not doc.get("raised_via"):
		doc.raised_via = "Desk"


def close_resolved_issues():
	"""Daily: a Resolved issue nobody answered for 7 days closes by itself."""
	cutoff = add_days(now_datetime(), -REOPEN_DAYS)
	names = frappe.db.sql_list(
		"select name from tabIssue where status = 'Resolved' and coalesce(resolved_on, modified) <= %s", cutoff
	)
	for name in names:
		frappe.db.set_value("Issue", name, "status", "Closed")
		_note(name, "Closed automatically: no response within 7 days of being resolved.")
	frappe.db.commit()
	return len(names)


def on_staff_reply(doc, method=None):
	"""Communication after_insert: a staff reply on an Issue tells the resident on WhatsApp."""
	if doc.reference_doctype == "Issue" and doc.communication_type == "Communication" and doc.sent_or_received == "Sent":
		frappe.enqueue("estate_ops.whatsapp.notify.send_issue_reply", enqueue_after_commit=True, issue=doc.reference_name, communication=doc.name)


def backfill_customers():
	"""after_migrate, idempotent. WhatsApp REPORT ran as Guest and ERPNext clears Issue.customer
	for Guests, so those issues never reached the portal's Issues page. Give each the Customer
	of its reporter (their latest occupancy), and mark where the old ones came from."""
	if not frappe.db.has_column("Issue", "raised_via"):
		return
	rows = frappe.db.sql("select name, contact from tabIssue where (customer is null or customer = '') and contact is not null and contact != ''", as_dict=True)
	for row in rows:
		customer = frappe.db.sql(
			"""select customer from `tabUnit Occupant` where parenttype = 'Unit' and contact = %s and customer is not null
			order by active_from desc, creation desc limit 1""",
			row.contact,
		)
		if customer:
			frappe.db.set_value("Issue", row.name, "customer", customer[0][0], update_modified=False)
	frappe.db.sql("update tabIssue set raised_via = 'WhatsApp' where (raised_via is null or raised_via = '') and raised_by = 'Guest'")
