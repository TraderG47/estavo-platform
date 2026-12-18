"""A notice: a Banner (shown to everyone once published, as before) or an Announcement (sent to a chosen audience).
Status changes only through the actions in estate_ops/announcements/service.py; the rules here hold for the desk, a
direct call and an import alike (spec addendum §0, §2, §6)."""

import os
import re

import frappe
from frappe.model.document import Document
from frappe.utils import cint, sanitize_html

from estate_ops.announcements import rules
from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

MAX_TITLE = 80
MAX_BYTES = 10 * 1024 * 1024
ALLOWED = (".pdf", ".jpg", ".jpeg", ".png")
CONTENT = ("type", "company", "subject", "detail", "priority", "ask_acknowledgement", "send_whatsapp", "also_email", "send_at", "reminder_days", "visible_until")
_MEDIA = re.compile(r"<\s*(script|style|iframe|object|embed|video|audio|img|svg|form)\b[^>]*>(.*?<\s*/\s*\1\s*>)?", re.I | re.S)


def _snapshot(doc) -> tuple:
	rows = [tuple(str(r.get(f) or "") for f in ("mode", "audience_group", "people", "block", "building", "unit", "tag", "contact")) for r in doc.audience]
	return tuple(str(doc.get(f) or "") for f in CONTENT), rows, [r.file for r in doc.attachments]


class EstateNotice(Document):
	def before_insert(self):
		if not self.flags.announcement_action:
			self.status = "Draft"
			for field in ("approved_by", "posted_on", "reminder_done_on", "manual_reminder_on", "withdrawn_on", "archived_on"):
				self.set(field, None)

	def validate(self):
		if not self.flags.announcement_action:
			self.check_who_and_when()
		if self.subject and len(self.subject) > MAX_TITLE:
			frappe.throw(f"The title can be at most {MAX_TITLE} characters.")
		self.detail = _MEDIA.sub("", sanitize_html(self.detail or "", always_sanitize=True))
		if self.type == "Announcement":
			self.check_limits()

	def check_who_and_when(self):
		rules.require_writer()
		before = self.get_doc_before_save()
		was_banner = before and before.type == "Banner"
		if (self.type == "Banner" or was_banner) and not rules.is_approver():
			frappe.throw("Only the Estate Administrator, Estate President or System Manager can create or change a banner.", frappe.PermissionError)
		if not before:
			return
		if self.status != before.status:
			frappe.throw("The status changes through the buttons on the notice, not by editing it.")
		if _snapshot(self) == _snapshot(before):
			return
		if before.status in ("Sending", "Sent", "Cancelled"):
			frappe.throw("A notice that has been sent or cancelled cannot be edited. Write a new one.")
		if before.status == "Scheduled" and rules.needs_approval(self.company):
			# editing after approval sends it back for approval; an approver's own edit is its approval
			if rules.is_approver():
				self.approved_by = frappe.session.user
			else:
				self.status, self.approved_by = "Pending approval", None

	def check_limits(self):
		most = cint(get_setting(self.company, "announcement_max_attachments"))
		if len(self.attachments) > most:
			frappe.throw(f"At most {most} attachments.")
		for row in self.attachments:
			if os.path.splitext(row.file or "")[1].lower() not in ALLOWED:
				frappe.throw("Attachments must be PDF, JPG or PNG files.")
			if not row.file.startswith("/private/files/"):
				frappe.throw("Attach the file as private: a notice file never has a public address.")
			size = frappe.db.get_value("File", {"file_url": row.file}, "file_size")
			if cint(size) > MAX_BYTES:
				frappe.throw("Each attachment can be at most 10 MB.")
		limit = cint(get_setting(self.company, "announcement_reminder_max_days"))
		if self.reminder_days and not 1 <= cint(self.reminder_days) <= limit:
			frappe.throw(f"The reminder can be 1 to {limit} days after sending.")

	def on_trash(self):
		if self.status in ("Sending", "Sent"):
			frappe.throw("A sent notice is not deleted: withdraw it.")
