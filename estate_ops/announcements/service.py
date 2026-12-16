"""Publishing, approving, sending, reminding, withdrawing and archiving notices (spec addendum §2, §4, §8)."""

import frappe
from frappe.utils import add_days, cint, escape_html, getdate, now_datetime, today

from estate_ops.announcements import audience as audience_mod
from estate_ops.announcements import links, rules
from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.whatsapp import client, delivery, notify

KEY = "new_notice"
WAITING = "Waiting for template approval"
MARKETING = "Stopped: Meta lists the template as Marketing"
LOG = "Estate Notification Log"


def _notice(name, company_check=True):
	doc = frappe.get_doc("Estate Notice", name)
	if company_check:
		doc.check_permission("read")
	return doc


def _set(doc, **values):
	doc.flags.announcement_action = True
	doc.flags.ignore_permissions = True
	doc.update(values)
	doc.save()


def _comment(doc, text):
	doc.add_comment("Info", text)


def _announcement(doc):
	if doc.type != "Announcement":
		frappe.throw("Only an announcement can be sent.")


# --- banners --------------------------------------------------------------------------------


@frappe.whitelist()
def publish_banner(name: str):
	rules.require_approver()
	doc = _notice(name)
	if doc.type != "Banner" or doc.status != "Draft":
		frappe.throw("Only a draft banner can be published.")
	_set(doc, status="Published", posted_on=now_datetime())
	_comment(doc, "Published.")


@frappe.whitelist()
def unpublish_banner(name: str):
	rules.require_approver()
	doc = _notice(name)
	if doc.type != "Banner" or doc.status != "Published":
		frappe.throw("Only a published banner can be unpublished.")
	_set(doc, status="Draft", posted_on=None)
	_comment(doc, "Unpublished.")


# --- announcements --------------------------------------------------------------------------


@frappe.whitelist()
def preview(name: str) -> dict:
	rules.require_writer()
	doc = _notice(name)
	_announcement(doc)
	people = audience_mod.resolve(doc)
	return {
		"count": len(people), "reachable": sum(p["reachable"] == "Yes" for p in people),
		"people": [{"name": p["name"], "unit": p["address"], "role": p["role"], "reachable": p["reachable"]} for p in people],
	}


def _check_ready(doc):
	_announcement(doc)
	if not doc.audience:
		frappe.throw("Choose an audience first.")
	if not audience_mod.resolve(doc):
		frappe.throw("The audience is empty: nobody would receive this.")


def _schedule(doc, approved_by):
	_set(doc, status="Scheduled", approved_by=approved_by, send_at=doc.send_at or now_datetime())
	_comment(doc, "Scheduled.")


@frappe.whitelist()
def submit(name: str) -> str:
	"""Draft -> Pending approval (an Estate Office draft while approval is on), otherwise Scheduled."""
	rules.require_writer()
	doc = _notice(name)
	if doc.status != "Draft":
		frappe.throw("Only a draft can be submitted.")
	_check_ready(doc)
	if not rules.is_approver() and rules.needs_approval(doc.company):
		_set(doc, status="Pending approval")
		_comment(doc, "Sent for approval.")
	else:
		_schedule(doc, frappe.session.user if rules.is_approver() else None)
	return doc.status


@frappe.whitelist()
def approve(name: str) -> str:
	rules.require_approver()
	doc = _notice(name)
	if doc.status != "Pending approval":
		frappe.throw("This notice is not waiting for approval.")
	_check_ready(doc)
	_schedule(doc, frappe.session.user)
	return doc.status


@frappe.whitelist()
def cancel(name: str):
	doc = _notice(name)
	rules.require_control(doc)
	if doc.status not in ("Draft", "Pending approval", "Scheduled"):
		frappe.throw("Sending has started: withdraw it instead.")
	_set(doc, status="Cancelled")
	_comment(doc, "Cancelled.")


@frappe.whitelist()
def withdraw(name: str, reason: str):
	doc = _notice(name)
	rules.require_control(doc)
	reason = notify.clean(reason or "")
	if doc.status not in ("Sending", "Sent") or doc.withdrawn_on:
		frappe.throw("Only a sent notice can be withdrawn.")
	if not reason:
		frappe.throw("Give the reason for withdrawing it.")
	_set(doc, status="Sent", withdrawn_on=now_datetime(), withdrawn_by=frappe.session.user, withdrawn_reason=reason)
	frappe.db.set_value("Announcement Recipient", {"announcement": name, "whatsapp_status": "Queued"}, "whatsapp_status", "Not sent: withdrawn")
	_comment(doc, f"Withdrawn: {escape_html(reason)}")


# --- sending --------------------------------------------------------------------------------


def on_board(doc) -> bool:
	return (doc.type == "Announcement" and doc.status in ("Sending", "Sent") and not doc.withdrawn_on and not doc.archived_on
		and (not doc.visible_until or getdate(doc.visible_until) >= getdate(today())))


def fix_recipients(doc):
	"""The list is fixed at the moment of sending: the board entries."""
	people = audience_mod.resolve(doc)
	for p in people:
		frappe.get_doc({
			"doctype": "Announcement Recipient", "announcement": doc.name, "company": doc.company, "contact": p["contact"], "guard": p["guard"],
			"user": p["user"], "person_name": p["name"], "unit": p["unit"], "role": p["role"], "phone": p["phone"], "email": p["email"],
			"reachable": p["reachable"], "whatsapp_status": "Queued",
		}).insert(ignore_permissions=True)
	summary = "; ".join(f"{r.mode} {r.audience_group} {r.block or r.building or r.unit or r.tag or r.contact or ''}".strip() for r in doc.audience)
	_set(doc, status="Sending", posted_on=now_datetime(), audience_summary=f"{summary}: {len(people)} people",
		visible_until=doc.visible_until or add_days(today(), cint(get_setting(doc.company, "announcement_default_visible_days"))))


def _title(doc) -> str:
	return notify.clean(f"IMPORTANT: {doc.subject}" if doc.priority == "Important" else doc.subject)


def _template_blocker(company) -> tuple:
	"""(template name, None) when it can be used, else (None, why not)."""
	name = notify.template_name(company, KEY)
	if not name:
		return None, WAITING
	row = frappe.db.get_value("WhatsApp Template Status", name, ["status", "category"], as_dict=True)
	if row and row.category == "MARKETING":
		return None, MARKETING
	if row and row.status != "APPROVED":
		return None, WAITING
	return name, None


def send_pointer(doc, recipient) -> str:
	"""One WhatsApp pointer to one recipient: free-form with a link button inside the 24-hour window, else the template."""
	if not cint(doc.send_whatsapp):
		return "Not requested"
	if recipient.reachable != "Yes":
		return "Not sent"
	reference = ("Estate Notice", f"{doc.name}:{recipient.name}")
	if not notify.enabled(doc.company):  # a bulk send, whatever the audience size
		notify._log(KEY, notify.SUPPRESSED, "WhatsApp", reference, recipient.contact)
		return "Suppressed"
	title, token = _title(doc), links.make_token(recipient.name, doc.visible_until)
	to = notify.wa_id(recipient.phone)
	try:
		if recipient.contact and notify.in_session_window(recipient.contact):
			body = f"{doc.company} has posted a new notice for you: {title}. Tap below to read it."
			response, detail = client.send_link_message(to, body, "Read notice", links.url(token)), f"link button {links.url(token)}"
		else:
			template, why = _template_blocker(doc.company)
			if not template:
				notify._log(KEY, "Skipped", "WhatsApp", reference, recipient.contact, why)
				return why
			response, detail = client.send_template_message(to, template, [title], button_params=[token]), f"{template} {links.url(token)}"
	except Exception:
		frappe.log_error(title="Announcement pointer not delivered", message=f"{doc.name} / {recipient.name}")
		notify._log(KEY, "Failed", "WhatsApp", reference, recipient.contact)
		return "Failed"
	message_id = delivery.message_id_of(response)
	notify._log(KEY, "Sent", "WhatsApp", reference, recipient.contact, detail, message_id=message_id)
	frappe.db.set_value("Announcement Recipient", recipient.name, "message_id", message_id, update_modified=False)
	return "Sent"


def send_email_copy(doc, recipient) -> str | None:
	if not cint(doc.also_email):
		return None
	address = notify._real_email(recipient.email)
	if not address:
		return "No email address"
	reference = ("Estate Notice", f"{doc.name}:{recipient.name}")
	if not notify.enabled(doc.company):
		notify._log(KEY, notify.SUPPRESSED, "Email", reference, recipient.contact)
		return "Suppressed"
	link = links.url(links.make_token(recipient.name, doc.visible_until))
	try:
		frappe.sendmail(recipients=[address], subject=_title(doc),
			message=notify._html(f"{escape_html(doc.company)} has posted a new notice for you: {escape_html(_title(doc))}.", f"Read it here: {link}"))
	except Exception:
		frappe.log_error(title="Announcement email not sent", message=f"{doc.name} / {recipient.name}")
		return "Failed"
	notify._log(KEY, "Sent", "Email", reference, recipient.contact, "copy")
	return "Sent"


RECIPIENT_FIELDS = ["name", "contact", "phone", "email", "reachable"]


def _send_batch(doc) -> None:
	limit = max(1, cint(get_setting(doc.company, "announcement_batch_per_minute")))
	queued = frappe.get_all("Announcement Recipient", filters={"announcement": doc.name, "whatsapp_status": "Queued"}, fields=RECIPIENT_FIELDS, limit=limit)
	for recipient in queued:
		frappe.db.set_value("Announcement Recipient", recipient.name, {"whatsapp_status": send_pointer(doc, recipient), "email_status": send_email_copy(doc, recipient)})
		frappe.db.commit()  # a message that has gone is on record at once: a crash never sends it twice
	if not frappe.db.exists("Announcement Recipient", {"announcement": doc.name, "whatsapp_status": "Queued"}):
		_set(doc, status="Sent")


def process_due():
	"""Every minute (hooks.py): start what is due, then send the next batch of each notice being sent."""
	with notify.bulk():
		for name in frappe.get_all("Estate Notice", filters={"type": "Announcement", "status": "Scheduled", "send_at": ["<=", now_datetime()]}, pluck="name"):
			fix_recipients(frappe.get_doc("Estate Notice", name))
			frappe.db.commit()
		for name in frappe.get_all("Estate Notice", filters={"type": "Announcement", "status": "Sending", "withdrawn_on": ["is", "not set"]}, pluck="name"):
			_send_batch(frappe.get_doc("Estate Notice", name))
			frappe.db.commit()


# --- reminders ------------------------------------------------------------------------------


def not_opened(name: str) -> list:
	return frappe.get_all("Announcement Recipient", filters={"announcement": name, "first_opened": ["is", "not set"]},
		fields=[*RECIPIENT_FIELDS, "person_name", "unit", "role", "whatsapp_status"], order_by="person_name")


def _remind(doc) -> int:
	sent = 0
	with notify.bulk():
		for recipient in not_opened(doc.name):
			if recipient.reachable == "Yes" and send_pointer(doc, recipient) == "Sent":
				frappe.db.set_value("Announcement Recipient", recipient.name, "reminder_sent_on", now_datetime())
				sent += 1
				frappe.db.commit()
	return sent


@frappe.whitelist()
def send_reminder(name: str) -> int:
	"""One manual reminder per announcement, to those who have not opened it."""
	doc = _notice(name)
	rules.require_control(doc)
	if not on_board(doc) or doc.status != "Sent":
		frappe.throw("A reminder can be sent for a notice that has been sent and is still on the board.")
	if doc.manual_reminder_on:
		frappe.throw("A reminder has already been sent for this notice.")
	_set(doc, manual_reminder_on=now_datetime())
	sent = _remind(doc)
	_comment(doc, f"Reminder sent to {sent}.")
	return sent


def send_due_reminders():
	"""Hourly (hooks.py): the automatic reminder, once, N days after sending."""
	rows = frappe.get_all("Estate Notice", filters={"type": "Announcement", "status": "Sent", "reminder_days": [">", 0], "reminder_done_on": ["is", "not set"]}, pluck="name")
	for name in rows:
		doc = frappe.get_doc("Estate Notice", name)
		if not on_board(doc) or add_days(doc.posted_on, cint(doc.reminder_days)) > now_datetime():
			continue
		_set(doc, reminder_done_on=now_datetime())
		_comment(doc, f"Automatic reminder sent to {_remind(doc)}.")
		frappe.db.commit()


# --- tracker --------------------------------------------------------------------------------


def counts(name: str) -> dict:
	rows = frappe.get_all("Announcement Recipient", filters={"announcement": name}, fields=["reachable", "whatsapp_status", "message_id", "first_opened", "acknowledged_on"])
	ids = [r.message_id for r in rows if r.message_id]
	states = dict(frappe.db.sql(f"select message_id, delivery_status from `tab{LOG}` where message_id in %s", (tuple(ids),))) if ids else {}
	delivered = sum((states.get(r.message_id) or "").lower() in ("delivered", "read") for r in rows if r.message_id)
	return {
		"recipients": len(rows), "reachable": sum(r.reachable == "Yes" for r in rows), "delivered": delivered,
		"opened": sum(bool(r.first_opened) for r in rows), "acknowledged": sum(bool(r.acknowledged_on) for r in rows),
		"failed": sum(r.whatsapp_status == "Failed" or (states.get(r.message_id) or "").lower() == "failed" for r in rows),
	}


@frappe.whitelist()
def tracker(name: str) -> dict:
	"""Counts only, for everyone who may see a sent notice (the Accountant and Auditor see no names)."""
	doc = _notice(name)
	if doc.reach_counts:
		return frappe.parse_json(doc.reach_counts)
	return counts(name)


@frappe.whitelist()
def export_not_opened(name: str):
	rules.require_writer()
	doc = _notice(name)
	import csv
	import io

	out = io.StringIO()
	writer = csv.writer(out)
	writer.writerow(["Name", "Unit", "Role", "Phone", "WhatsApp"])
	for r in not_opened(doc.name):
		writer.writerow([_safe(r.person_name), _safe(r.unit), r.role, _safe(r.phone), r.whatsapp_status])
	frappe.response.filename = f"not-opened-{doc.name}.csv"
	frappe.response.filecontent = out.getvalue()
	frappe.response.type = "download"


def _safe(value) -> str:
	text = str(value or "")
	return f"'{text}" if text[:1] in ("=", "+", "-", "@") else text  # a spreadsheet must not run a name as a formula


# --- retention (§8) -------------------------------------------------------------------------


def archive_old():
	"""Nightly. After the retention period the body, attachments and recipient rows go; title, dates, audience summary and
	reach counts stay. Never run by the Message dry run."""
	for company in frappe.get_all("Estate Settings", pluck="name"):
		cutoff = add_days(now_datetime(), -max(90, cint(get_setting(company, "announcement_retention_days"))))
		for name in frappe.get_all("Estate Notice", filters={"company": company, "type": "Announcement", "status": "Sent",
				"posted_on": ["<", cutoff], "archived_on": ["is", "not set"]}, pluck="name", limit=50):
			doc = frappe.get_doc("Estate Notice", name)
			reach = frappe.as_json(counts(name))
			urls = [r.file for r in doc.attachments]
			_set(doc, detail="(archived)", attachments=[], reach_counts=reach, archived_on=now_datetime())
			for file in frappe.get_all("File", filters={"file_url": ["in", urls or [""]], "attached_to_doctype": "Estate Notice", "attached_to_name": name}, pluck="name"):
				frappe.delete_doc("File", file, force=1, ignore_permissions=True)
			frappe.db.delete("Announcement Recipient", {"announcement": name})
			frappe.db.commit()


# --- permissions ----------------------------------------------------------------------------


def permission_query(user=None):
	"""The Accountant and the Auditor list sent announcements only (never drafts)."""
	held = set(frappe.get_roles(user or frappe.session.user))
	if held & (rules.APPROVERS | {rules.OFFICE}):
		return ""
	return "(`tabEstate Notice`.status = 'Sent' and `tabEstate Notice`.type = 'Announcement')"


def has_permission(doc, ptype=None, user=None, **kwargs):
	held = set(frappe.get_roles(user or frappe.session.user))
	if held & (rules.APPROVERS | {rules.OFFICE}):
		return True
	return doc.type == "Announcement" and doc.status == "Sent" and ptype in (None, "read", "report")
