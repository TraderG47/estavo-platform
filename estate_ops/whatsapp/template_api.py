"""Submit the nine Kingsbay message templates to Meta and keep their status.

Meta's WhatsApp Business Management API: POST /{WABA_ID}/message_templates to
create, GET /{WABA_ID}/message_templates to read status. The token is the system
user token already in site_config (`whatsapp_access_token`); the WABA id is
`whatsapp_business_account_id` in site_config. Nothing here sends a message to a
resident and nothing touches the notifications master switch.
"""

import frappe
import requests
from frappe.utils import now_datetime

from estate_ops.whatsapp.client import GRAPH_API_VERSION
from estate_ops.whatsapp.prompts import NUMBER_CONFIRMATION_BODY, NUMBER_CONFIRMATION_FOOTER

PORTAL = "https://portal.kingsbayestate.com.ng"
FOOTER = "Kingsbay Estate"
SUPPORT_EMAIL = "support@kingsbayestate.com.ng"
ROLES = ("Estate Manager", "Estate President", "System Manager")
DOCTYPE = "WhatsApp Template Status"

# Submission order: billing first (#3, #4, #5), then the rest. Must match
# docs/whatsapp-templates.md. `field` is the Estate Settings field that holds the name.
# "Pay now": a pay-only link (/p/<token>, valid 7 days) that opens that unit's pay page and nothing else.
PAY_BUTTON = {
	"type": "URL", "text": "Pay now", "url": f"{PORTAL}/p/{{{{1}}}}",
	"example": [f"{PORTAL}/p/Z2FicmllbHwxNzkwMDAwMDAw.k3J9xQ2mLp8Rt5Vw1Zc7Ab"],
}

TEMPLATES = [
	{
		"key": "invoice_issued", "name": "kingsbay_invoice_issued", "field": "wa_template_invoice_issued",
		"body": "Hello, a new invoice {{1}} for {{2}} has been issued on your Kingsbay Estate account. Payment is due on {{3}}. You can view and pay it using the button below.",
		"samples": ["ACC-SINV-2026-00123", "₦25,000.00", "30 Nov 2026"],
		"buttons": [{"type": "URL", "text": "Pay now", "url": f"{PORTAL}/my-estate/pay"}],
	},
	{
		"key": "payment_receipt", "name": "kingsbay_payment_receipt", "field": "wa_template_payment_receipt",
		"body": "We have recorded your payment of {{1}} on {{2}}, reference {{3}}. Thank you. You can view your receipt using the button below.",
		"samples": ["₦25,000.00", "12 Nov 2026", "TRF-77120345"],
		"buttons": [
			{
				"type": "URL", "text": "View receipt", "url": f"{PORTAL}/my-estate/receipt/{{{{1}}}}",
				"example": [f"{PORTAL}/my-estate/receipt/ACC-PAY-2026-00045"],
			}
		],
	},
	{
		"key": "payment_reminder", "name": "kingsbay_payment_reminder", "field": "wa_template_payment_reminder",
		"body": "Reminder: invoice {{1}} for {{2}} has a due date of {{3}} and is not yet fully paid. Please make payment using the link below.",
		"samples": ["ACC-SINV-2026-00123", "₦25,000.00", "30 Nov 2026"],
		"buttons": [{"type": "URL", "text": "Pay now", "url": f"{PORTAL}/my-estate/pay"}],
	},
	{
		# Replaces kingsbay_verification_prompt, which Meta reclassified as MARKETING.
		"key": "verification_prompt", "name": "kingsbay_number_confirmation", "field": "wa_template_verification_prompt",
		"body": NUMBER_CONFIRMATION_BODY,
		"samples": ["Gabriel Adeyemo", "House 17, Unit 2"],
		"buttons": [{"type": "QUICK_REPLY", "text": "YES"}, {"type": "QUICK_REPLY", "text": "NO"}],
		"footer": NUMBER_CONFIRMATION_FOOTER,
	},
	{
		"key": "household_invite", "name": "kingsbay_household_invite", "field": "wa_template_household_invite",
		"body": "Hello, {{1}} has added you to the household of {{2}} on the Kingsbay Estate WhatsApp line. To confirm this is your number, tap Confirm or reply HI. If this is a mistake, you can ignore it.",
		"samples": ["Ngozi", "Block A, Flat 4"],
		"buttons": [{"type": "QUICK_REPLY", "text": "Confirm"}],
	},
	{
		"key": "landlord_escalation", "name": "kingsbay_landlord_overdue", "field": "owner_escalation_template",
		"body": "Notice from Kingsbay Estate: the account for {{1}} in your property is overdue. Please contact the estate office for details.",
		"samples": ["Block A, Flat 4"],
		"buttons": [],
	},
	{
		"key": "issue_update", "name": "kingsbay_issue_update", "field": "wa_template_issue_update",
		"body": "Your report {{1}} is now {{2}}. If anything is still wrong, reply to this message or contact the estate office.",
		"samples": ["ISS-2026-00017", "Resolved"],
		"buttons": [],
	},
	{
		"key": "monthly_statement", "name": "kingsbay_monthly_statement", "field": "wa_template_monthly_statement",
		"body": "Your Kingsbay Estate statement for {{1}} is now available. Use the button below to view it.",
		"samples": ["October 2026"],
		"buttons": [{"type": "URL", "text": "View statement", "url": f"{PORTAL}/my-estate/statement"}],
	},
	{
		"key": "levy_notice", "name": "kingsbay_levy_notice", "field": "wa_template_levy_notice",
		"body": "A new levy has been approved for your estate: {{1}}, at {{2}} per unit. It will be invoiced on {{3}}. For questions, please contact the estate office.",
		"samples": ["New gatehouse construction", "₦15,000", "1 Dec 2026"],
		"buttons": [],
	},
	{
		"key": "pre_due_reminder", "name": "kingsbay_pre_due_reminder", "field": "wa_template_pre_due",
		"body": "Reminder from Kingsbay Estate: your charges of {{1}} for {{2}} fall due on {{3}}. Please pay before the due date using the button below.",
		"samples": ["₦23,000", "November 2026", "1 Dec 2026"],
		"buttons": [PAY_BUTTON],
	},
	{
		"key": "overdue_notice", "name": "kingsbay_overdue_notice", "field": "wa_template_overdue",
		"body": "Notice from Kingsbay Estate: the account for {{1}} has unpaid estate charges (excluding LAWMA): {{2}}. The total owed is {{3}}. If this is not paid by {{4}}, estate services for your household will be withdrawn, including all access codes. Please pay using the button below.",
		"samples": ["House 17, Unit 2", "January 2027 ₦16,000; February 2027 ₦16,000", "₦32,000", "1 April 2027"],
		"buttons": [PAY_BUTTON],
	},
	{
		# Version 2 (approved 14 Dec 2026): no month count ("1 months"). Version 1 took it as {{2}}; see reminders.send_suspended.
		"key": "account_suspended", "name": "kingsbay_account_suspended", "version": 2, "field": "wa_template_suspended",
		"body": "Notice from Kingsbay Estate: estate services for {{1}} have been withdrawn because the account has overdue estate charges (excluding LAWMA). All access codes for your household are cancelled and new ones cannot be created. Paying at least {{2}} restores your services. Please pay using the button below.",
		"samples": ["House 17, Unit 2", "₦24,000"],
		"buttons": [PAY_BUTTON],
	},
	{
		"key": "services_restored", "name": "kingsbay_services_restored", "field": "wa_template_restored",
		"body": "Update from Kingsbay Estate: estate services for {{1}} have been restored following your payment. The balance still owed is {{2}}. Access codes cancelled earlier are not restored, but you can create new ones.",
		"samples": ["House 17, Unit 2", "₦24,000"],
		"buttons": [{"type": "URL", "text": "View account", "url": f"{PORTAL}/my-estate"}],
	},
	{
		"key": "lawma_reminder", "name": "kingsbay_lawma_reminder", "field": "wa_template_lawma",
		"body": "Reminder from Kingsbay Estate: your LAWMA fee for {{1}} ({{2}}) is unpaid. Please pay now, or LAWMA will not collect your waste this month. Use the button below to pay.",
		"samples": ["October 2026", "₦7,000"],
		"buttons": [PAY_BUTTON],
	},
	{
		"key": "credit_low", "name": "kingsbay_credit_low", "field": "wa_template_credit_low",
		"body": "Reminder from Kingsbay Estate: your account credit of {{1}} will not cover your charges of {{2}} due on {{3}}. Please top up at least {{4}} using the button below.",
		"samples": ["₦10,000", "₦23,000", "1 Dec 2026", "₦13,000"],
		"buttons": [PAY_BUTTON],
	},
	{
		"key": "new_notice", "name": "kingsbay_new_notice", "field": "wa_template_new_notice",
		"body": "Kingsbay Estate has posted a new notice for you: {{1}}. Tap below to read it.",
		"samples": ["Water supply maintenance on Saturday"],
		"buttons": [{"type": "URL", "text": "Read notice", "url": f"{PORTAL}/n/{{{{1}}}}", "example": [f"{PORTAL}/n/abc123.def456"]}],
	},
	{
		# Meta does not allow a body to end with a variable, so a closing sentence follows {{3}}.
		"key": "role_change", "name": "kingsbay_role_change", "field": "wa_template_role_change",
		"body": "Update from Kingsbay Estate: your role for {{1}} is now {{2}}. {{3}} Reply HELP to see what you can do.",
		"samples": ["House 17, Unit 2", "Deputy", "You can now manage the household and pay bills."],
		"buttons": [],
	},
	{
		# Gate check-in notice to the code issuer, outside the 24-hour window. No access code in the wording
		# (Meta read "access code" as a passcode and classed it Authentication). Standard codes, and the final
		# use of a Special code.
		"key": "visitor_pass_used", "name": "kingsbay_visitor_pass_used", "field": "wa_template_visitor_pass_used",
		"body": "Update on the visitor pass you created for {{1}}: entry was confirmed at {{2}} on {{3}} by {{4}}. This pass has now expired.",
		"samples": ["Tunde", "Main Gate", "24 Nov, 8:15 AM", "Musa A."],
		"buttons": [],
	},
	{
		# A Special code with uses left: {{2}} "1 person"/"n people", {{6}} "1 entry"/"n entries".
		"key": "visitor_pass_checkin", "name": "kingsbay_visitor_pass_checkin", "field": "wa_template_visitor_pass_checkin",
		"body": "Update on the visitor pass you created for {{1}}: entry for {{2}} was confirmed at {{3}} on {{4}} by {{5}}. {{6}} left on this pass.",
		"samples": ["Tunde", "2 people", "Main Gate", "24 Nov, 8:15 AM", "Musa A.", "2 entries"],
		"buttons": [],
	},
	{
		"key": "access_hold", "name": "kingsbay_access_hold", "field": "wa_template_access_hold",
		"body": "Notice from Kingsbay Estate: the access-code service for {{1}} has been placed on hold at the request of {{2}}. Please contact them to restore it.",
		"samples": ["Willcrown Block 3, Flat 4", "Willcrown management"],
		"buttons": [],
	},
	{
		"key": "access_hold_payment", "name": "kingsbay_access_hold_payment", "field": "wa_template_access_hold_payment",
		"body": "Update from Kingsbay Estate: the hold on the access-code service for {{1}} has been lifted. The service will be restored once this month's access-code invoice of {{2}} is paid. Send PAY to pay now.",
		"samples": ["Willcrown Block 3, Flat 4", "₦400"],
		"buttons": [],
	},
	{
		"key": "access_hold_lifted", "name": "kingsbay_access_hold_lifted", "field": "wa_template_access_hold_lifted",
		"body": "Kingsbay Estate account update: the access hold on {{1}} was lifted on {{2}}. The gate entry service for this unit is active again. Passes cancelled during the hold remain cancelled.",
		"samples": ["Willcrown Banana (Block 3), Flat 4", "5 Dec 2026"],
		"buttons": [],
	},
	{
		"key": "moveout_clearance_request", "name": "kingsbay_moveout_clearance_request", "field": "wa_template_moveout_clearance_request",
		"body": "Notice from Kingsbay Estate: {{1}} is due to move out of {{2}} on {{3}}. The household's outstanding balance is {{4}}. Any balance still unpaid on that date may be moved to your account as the owner. Send LOGIN to this number and confirm the move-out under My properties.",
		"samples": ["Ada Okafor", "House 17, Unit 2", "31 Dec 2026", "₦16,000"],
		"buttons": [],
	},
	{
		"key": "moveout_cleared", "name": "kingsbay_moveout_cleared", "field": "wa_template_moveout_cleared",
		"body": "Update from Kingsbay Estate: the move-out from {{1}} expected on {{2}} has been cleared. The estate office will complete it.",
		"samples": ["House 17, Unit 2", "31 Dec 2026"],
		"buttons": [],
	},
	{
		"key": "moveout_override_notice", "name": "kingsbay_moveout_override_notice", "field": "wa_template_moveout_override_notice",
		"body": "Notice from Kingsbay Estate: the move-out from {{1}} expected on {{2}} was cleared by the Estate President. The household's outstanding balance is {{3}}. Please contact the estate office with any question.",
		"samples": ["House 17, Unit 2", "31 Dec 2026", "₦16,000"],
		"buttons": [],
	},
	{
		"key": "moveout_debt_transfer", "name": "kingsbay_moveout_debt_transfer", "field": "wa_template_moveout_debt_transfer",
		"body": "Notice from Kingsbay Estate: an unpaid balance for {{1}} of {{2}} has been moved to your account following the tenant's move-out. Send BALANCE to see your account.",
		"samples": ["House 17, Unit 2", "₦16,000"],
		"buttons": [],
	},
	{
		"key": "ownership_change_submitted", "name": "kingsbay_ownership_change_submitted", "field": "wa_template_ownership_change_submitted",
		"body": "Update from Kingsbay Estate: your change of ownership request for {{1}} was received on {{2}}. The estate office will review it and tell you the outcome.",
		"samples": ["House 17, Unit 2", "5 Dec 2026"],
		"buttons": [],
	},
	{
		"key": "ownership_change_approved", "name": "kingsbay_ownership_change_approved", "field": "wa_template_ownership_change_approved",
		"body": "Update from Kingsbay Estate: the change of ownership for {{1}} was approved on {{2}}. The new owner is now on record for this unit.",
		"samples": ["House 17, Unit 2", "5 Dec 2026"],
		"buttons": [],
	},
	{
		"key": "new_owner_welcome", "name": "kingsbay_new_owner_welcome", "field": "wa_template_new_owner_welcome",
		"body": "Welcome to Kingsbay Estate. You are now on record as an owner of {{1}} from {{2}}. Send LOGIN to this number to see your account.",
		"samples": ["House 17, Unit 2", "5 Dec 2026"],
		"buttons": [],
	},
	{
		"key": "owner_changed_tenant_notice", "name": "kingsbay_owner_changed_tenant_notice", "field": "wa_template_owner_changed_tenant",
		"body": "Update from Kingsbay Estate: the owner of {{1}} has changed. Your household and your account with the estate stay as they are.",
		"samples": ["House 17, Unit 2"],
		"buttons": [],
	},
]
BY_KEY = {t["key"]: t for t in TEMPLATES}


# --- Graph API ---------------------------------------------------------------

def _config():
	token = frappe.conf.get("whatsapp_access_token")
	waba = frappe.conf.get("whatsapp_business_account_id")
	if not token:
		frappe.throw("whatsapp_access_token is not set in site_config.json")
	if not waba:
		frappe.throw("whatsapp_business_account_id (the WhatsApp Business Account ID) is not set in site_config.json")
	return token, str(waba)


def _graph_error(response):
	try:
		error = response.json().get("error", {})
		return f"{error.get('message', response.text[:200])} (code {error.get('code')}, subcode {error.get('error_subcode')})"
	except Exception:
		return f"HTTP {response.status_code}"


def fetch_remote() -> dict:
	"""All templates on the WABA, by name -> {id, status, category, rejected_reason, previous_category}."""
	token, waba = _config()
	url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{waba}/message_templates"
	params = {"fields": "id,name,status,category,previous_category,rejected_reason,language", "limit": 100}
	found = {}
	while url:
		response = requests.get(url, params=params, headers={"Authorization": f"Bearer {token}"}, timeout=30)
		if not response.ok:
			frappe.throw(f"Meta template list failed: {_graph_error(response)}")
		data = response.json()
		for item in data.get("data", []):
			found[item["name"]] = item
		url = (data.get("paging") or {}).get("next")
		params = None  # `next` already carries them
	return found


def build_payload(definition: dict, name: str) -> dict:
	body = {"type": "BODY", "text": definition["body"]}
	if definition["samples"]:
		body["example"] = {"body_text": [list(definition["samples"])]}
	components = [body, {"type": "FOOTER", "text": definition.get("footer", FOOTER)}]
	if definition["buttons"]:
		components.append({"type": "BUTTONS", "buttons": [dict(b) for b in definition["buttons"]]})
	return {"name": name, "category": "UTILITY", "language": "en", "components": components}


def create_remote(definition: dict, name: str) -> dict:
	token, waba = _config()
	response = requests.post(
		f"https://graph.facebook.com/{GRAPH_API_VERSION}/{waba}/message_templates",
		json=build_payload(definition, name),
		headers={"Authorization": f"Bearer {token}"},
		timeout=30,
	)
	if not response.ok:
		raise TemplateSubmitError(_graph_error(response))
	return response.json()


class TemplateSubmitError(Exception):
	pass


def delete_remote(name: str) -> dict:
	"""Delete a template (all languages) from the WABA by name. Used once, to retire a template that
	Meta reclassified; it is never called by a job."""
	token, waba = _config()
	response = requests.delete(
		f"https://graph.facebook.com/{GRAPH_API_VERSION}/{waba}/message_templates", params={"name": name},
		headers={"Authorization": f"Bearer {token}"}, timeout=30,
	)
	if not response.ok:
		raise TemplateSubmitError(_graph_error(response))
	return response.json()


# --- local rows --------------------------------------------------------------

def ensure_rows():
	"""One row per template, without overwriting what exists. A definition reworded in the code carries its
	`version`, and gets a row named `<name>_v<version>`; the older row stays as the record of what was approved."""
	for definition in TEMPLATES:
		version = definition.get("version", 1)
		name = definition["name"] if version == 1 else f"{definition['name']}_v{version}"
		if frappe.db.exists(DOCTYPE, name):
			continue
		frappe.get_doc(
			{
				"doctype": DOCTYPE, "template_key": definition["key"], "template_name": name,
				"version": version, "status": "NOT SUBMITTED", "category": "UTILITY", "language": "en",
				"estate_settings_field": definition["field"],
			}
		).insert(ignore_permissions=True)


def _apply_remote(row_name: str, remote: dict):
	values = {
		"status": remote.get("status") or "PENDING",
		"category": remote.get("category") or "",
		"previous_category": remote.get("previous_category") or "",
		"rejection_reason": _reason(remote),
		"meta_template_id": remote.get("id") or "",
		"last_checked": now_datetime(),
		"last_error": "",
	}
	frappe.db.set_value(DOCTYPE, row_name, values)


def _reason(remote: dict) -> str:
	reason = remote.get("rejected_reason") or ""
	return "" if reason == "NONE" else reason


def submit_row(row_name: str) -> dict:
	"""Submit one row's template unless Meta already has that name; return a result dict."""
	row = frappe.get_doc(DOCTYPE, row_name)
	definition = BY_KEY[row.template_key]
	result = {"key": row.template_key, "template_name": row.name, "submitted": False}
	try:
		remote = fetch_remote().get(row.name)
		if remote:  # same name exists: report, never resubmit
			_apply_remote(row.name, remote)
			result.update(status=remote.get("status"), category=remote.get("category"), note="already exists")
			return result
		created = create_remote(definition, row.name)
		frappe.db.set_value(
			DOCTYPE, row.name,
			{
				"status": created.get("status") or "PENDING", "category": created.get("category") or "UTILITY",
				"meta_template_id": created.get("id") or "", "submitted_on": now_datetime(),
				"last_checked": now_datetime(), "last_error": "", "rejection_reason": "",
			},
		)
		result.update(submitted=True, status=created.get("status") or "PENDING", category=created.get("category"))
	except TemplateSubmitError as error:
		frappe.db.set_value(DOCTYPE, row.name, {"last_error": str(error)[:500], "last_checked": now_datetime()})
		result.update(status="ERROR", error=str(error))
	frappe.db.commit()
	return result


def submit_all() -> list:
	"""Submit every template in order; one failing doesn't stop the rest."""
	ensure_rows()
	frappe.db.commit()
	results = []
	for definition in TEMPLATES:
		if definition.get("hold"):  # wording awaiting approval: never submitted by submit_all
			results.append({"key": definition["key"], "template_name": definition["name"], "submitted": False, "status": "ON HOLD"})
			continue
		row = current_row(definition["key"], include_unsubmitted=True)
		results.append(submit_row(row))
	return results


def current_row(key: str, include_unsubmitted=False) -> str:
	"""The newest version row of a template key."""
	rows = frappe.get_all(DOCTYPE, filters={"template_key": key}, fields=["name", "version"], order_by="version desc", limit=1)
	return rows[0].name


# --- desk actions -------------------------------------------------------------

def _require_role():
	if not set(ROLES) & set(frappe.get_roles()):
		frappe.throw("Only an Estate Manager or System Manager can do this.", frappe.PermissionError)


@frappe.whitelist()
def submit_new_version(docname: str):
	"""After a rejection: submit `<base>_v2` (then _v3, …) of that template."""
	_require_role()
	row = frappe.get_doc(DOCTYPE, docname)
	definition = BY_KEY.get(row.template_key)
	if not definition:
		frappe.throw("Unknown template.")
	newest = frappe.get_all(DOCTYPE, filters={"template_key": row.template_key}, fields=["version"], order_by="version desc", limit=1)[0].version
	version = int(newest or 1) + 1
	name = f"{definition['name']}_v{version}"
	if frappe.db.exists(DOCTYPE, name):
		frappe.throw(f"{name} already exists.")
	frappe.get_doc(
		{
			"doctype": DOCTYPE, "template_key": row.template_key, "template_name": name, "version": version,
			"status": "NOT SUBMITTED", "category": "UTILITY", "language": "en", "estate_settings_field": definition["field"],
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()
	return submit_row(name)


@frappe.whitelist()
def refresh_statuses():
	_require_role()
	return sync_statuses()


# --- scheduled sync ----------------------------------------------------------

def sync_statuses():
	"""Every 6 hours: pull each template's status; fill settings on approval;
	email support on a rejection or a non-Utility category."""
	if not frappe.conf.get("whatsapp_business_account_id") or not frappe.conf.get("whatsapp_access_token"):
		return {"skipped": "WABA id or token not configured"}
	ensure_rows()
	try:
		remote = fetch_remote()
	except Exception:
		frappe.log_error(title="WhatsApp template status sync failed")
		return {"error": True}
	changed = []
	for row in frappe.get_all(DOCTYPE, fields=["name", "status", "category", "template_key", "notified_state"]):
		item = remote.get(row.name)
		if not item:
			continue
		_apply_remote(row.name, item)
		changed.append((row.name, item.get("status"), item.get("category")))
		_after_status(row.name, item)
	frappe.db.commit()
	return changed


def _after_status(name: str, remote: dict):
	status, category = remote.get("status"), remote.get("category")
	row = frappe.get_doc(DOCTYPE, name)
	if status == "APPROVED" and category == "UTILITY":
		fill_settings(row)
	bad = status == "REJECTED" or (category and category != "UTILITY")
	state = f"{status}/{category}" if bad else ""
	if bad and row.notified_state != state:
		_email_support(row, status, category, _reason(remote), remote.get("previous_category"))
		frappe.db.set_value(DOCTYPE, name, "notified_state", state)
	elif not bad and row.notified_state:
		frappe.db.set_value(DOCTYPE, name, "notified_state", "")


def fill_settings(row):
	"""Put an approved template name into the matching Estate Settings field,
	unless that field already names a different, non-older template."""
	definition = BY_KEY.get(row.template_key)
	if not definition:  # a retired template: nothing to fill
		return
	field = definition["field"]
	base = definition["name"]
	for company in frappe.get_all("Estate Settings", pluck="name"):
		current = (frappe.db.get_value("Estate Settings", company, field) or "").strip()
		if not current or current.startswith(base):
			newer = frappe.db.get_value(DOCTYPE, current, "version") if current else None
			if current != row.name and not (newer and newer > (row.version or 1)):  # an older, still approved, version never takes the field back
				frappe.db.set_value("Estate Settings", company, field, row.name)


def _email_support(row, status, category, reason, previous):
	if status == "REJECTED":
		subject = f"WhatsApp template rejected: {row.name}"
		line = f"Meta rejected {row.name}. Reason: {reason or 'not given'}."
	else:
		subject = f"WhatsApp template re-categorised: {row.name}"
		line = f"Meta now classes {row.name} as {category}" + (f" (was {previous})" if previous else "") + f"; status {status}."
	line += " Fix the wording and use 'Submit new version' on the WhatsApp Template Status entry, or appeal in WhatsApp Manager."
	try:
		frappe.sendmail(recipients=[SUPPORT_EMAIL], subject=subject, message=line, now=False)
	except Exception:
		frappe.log_error(title="WhatsApp template alert email failed")


@frappe.whitelist()
def submit_pending():
	"""Submit every template not yet on Meta, in submission order (idempotent)."""
	_require_role()
	return submit_all()


def after_migrate():
	ensure_rows()
