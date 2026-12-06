"""Issue links: https://portal.kingsbayestate.com.ng/i/<token>.

Like the pay link, a signed token (7 days, no session) but it names one Issue and opens
only that issue: read the thread, add a comment or photo, Confirm or Reopen. It is signed
with a different key from the pay link, so a pay token can never open an issue (or the
other way round), and it reaches no other issue or page."""

import base64
import hashlib
import hmac
import time

import frappe
from frappe import _

from estate_ops.portal import issues as issues_mod
from estate_ops.portal import link_log
from estate_ops.utils import system_user
from estate_ops.portal.paylink import VALID_DAYS
from estate_ops.whatsapp.ratelimit import check_rate_limit


def _key() -> bytes:
	return (frappe.local.conf.get("encryption_key") or frappe.local.conf.get("db_name") or "estate").encode() + b"/issue-link"


def _sign(payload: str) -> str:
	return base64.urlsafe_b64encode(hmac.new(_key(), payload.encode(), hashlib.sha256).digest())[:22].decode()


def make_token(issue: str, days: int = VALID_DAYS, now: float | None = None) -> str:
	expires = int((now if now is not None else time.time()) + days * 86400)
	payload = base64.urlsafe_b64encode(f"{issue}|{expires}".encode()).decode().rstrip("=")
	return f"{payload}.{_sign(payload)}"


def read_token(token: str | None, now: float | None = None):
	"""(issue, "ok") | (None, "expired") | (None, "invalid")."""
	try:
		payload, signature = (token or "").split(".")
		if not hmac.compare_digest(signature, _sign(payload)):
			return None, "invalid"
		issue, expires = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode().rsplit("|", 1)
		expires = int(expires)
	except Exception:
		return None, "invalid"
	if (now if now is not None else time.time()) > expires:
		return None, "expired"
	if not frappe.db.exists("Issue", issue):
		return None, "invalid"
	return issue, "ok"


def signed_issue(token: str | None) -> str | None:
	"""The Issue a token names, only if its signature is ours (it may have expired)."""
	try:
		payload, signature = (token or "").split(".")
		if not hmac.compare_digest(signature, _sign(payload)):
			return None
		return base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode().rsplit("|", 1)[0]
	except Exception:
		return None


def url(issue: str) -> str:
	return f"{frappe.utils.get_url()}/i/{make_token(issue)}"


def _issue(token):
	name, state = read_token(token)
	if state != "ok":
		link_log.issue_link(token, link_log.SUBMITTED)
		frappe.throw(_("This link has expired, send LOGIN on WhatsApp to open your account."), frappe.PermissionError)
	if not check_rate_limit(f"issuelink:{name}", limit=60, window_seconds=3600):
		frappe.throw(_("Too many requests. Please try again later."))
	issue = frappe.db.get_value("Issue", name, ["name", "customer", "contact"], as_dict=True)
	return issues_mod.own_issue(name, issue.customer), issue


@frappe.whitelist(allow_guest=True)
def act(token, action=None, comment=None):
	"""The forms on /i/<token>: comment (with photos), confirm, reopen. Then back to the page."""
	with system_user.acting_as(system_user.LINK):
		_act(token, action, comment)


def _act(token, action, comment):
	issue, row = _issue(token)
	by = (frappe.db.get_value("Contact", row.contact, "full_name") if row.contact else None) or "resident"
	try:
		if action == "confirm":
			issues_mod.confirm(issue.name, row.customer, f"{by} (via link)")
		elif action == "reopen":
			issues_mod.reopen(issue.name, row.contact, row.customer, comment, f"{by} (via link)")
		else:
			issues_mod.add_comment(issue.name, row.contact, row.customer, comment, frappe.request.files.getlist("photos") if frappe.request else [])
	except frappe.ValidationError as e:
		frappe.cache.set_value(f"issuelink_flash:{issue.name}", frappe.utils.strip_html(str(e)), expires_in_sec=60)
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = f"/i/{token}"


@frappe.whitelist(allow_guest=True)
def file(token, file):
	"""A photo on this issue (or on one of its comments) and nothing else."""
	issue, _row = _issue(token)
	attached = frappe.db.get_value("File", file, ["attached_to_doctype", "attached_to_name"], as_dict=True)
	ref = attached and (attached.attached_to_name if attached.attached_to_doctype == "Issue" else frappe.db.get_value("Communication", attached.attached_to_name, "reference_name") if attached.attached_to_doctype == "Communication" else None)
	if ref != issue.name:
		frappe.throw(_("You don't have access to this record."), frappe.PermissionError)
	doc = frappe.get_doc("File", file)
	with open(doc.get_full_path(), "rb") as f:
		frappe.local.response.filecontent = f.read()
	frappe.local.response.filename = doc.file_name
	frappe.local.response.type = "download"
