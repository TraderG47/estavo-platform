"""Outbound notifications by approved WhatsApp template and/or email.

* **Master switch** (Estate Settings > Automatic notifications enabled, default
  OFF): while off, no automatic notification is sent on any channel; each is
  logged as "Suppressed (notifications disabled)". Replies to resident commands
  are not "automatic".
* **Opt-in** (optin.py): no WhatsApp to a number that has not messaged the estate
  and confirmed with YES; the email is still sent; never sent later.
* **Dual channel** (invoice, reminder, receipt, statement): the WhatsApp template
  (once its name is set) AND an email copy with the PDF whenever the recipient has
  a real email address; email only while no template name is set.
* **WhatsApp first** (issue update, levy notice, landlord escalation): email only as a fallback when WhatsApp isn't available or fails.
* Each channel is logged in its own Estate Notification Log row. One channel
  failing never blocks the other, and duplicate protection is per channel.
* Recipients follow the occupancy model (`customer_recipient`): Primary Resident
  for occupant-billed accounts, Building owner for owner-billed; Household/Staff
  never get billing notices; Former Residents get no automatic notice at all.
"""

import re
from contextlib import contextmanager

import frappe

from estate_ops import branding
from estate_ops.utils.address import unit_address
from estate_ops.utils.money import naira
from frappe.utils import add_days, add_months, escape_html, formatdate, getdate, now_datetime, today

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.whatsapp import client, delivery, optin


# key -> Estate Settings field holding the approved template name.
SETTING_FIELDS = {
	"verification_prompt": "wa_template_verification_prompt",  # no longer sent; the setting stays
	"household_invite": "wa_template_household_invite",
	"invoice_issued": "wa_template_invoice_issued",
	"payment_receipt": "wa_template_payment_receipt",
	"payment_reminder": "wa_template_payment_reminder",
	"landlord_escalation": "owner_escalation_template",
	"issue_update": "wa_template_issue_update",
	"monthly_statement": "wa_template_monthly_statement",
	"levy_notice": "wa_template_levy_notice",
	"pre_due_reminder": "wa_template_pre_due",
	"overdue_notice": "wa_template_overdue",
	"account_suspended": "wa_template_suspended",
	"services_restored": "wa_template_restored",
	"lawma_reminder": "wa_template_lawma",
	"credit_low": "wa_template_credit_low",
	"role_change": "wa_template_role_change",
	"visitor_pass_used": "wa_template_visitor_pass_used",
	"visitor_pass_checkin": "wa_template_visitor_pass_checkin",
	"access_hold": "wa_template_access_hold",
	"access_hold_payment": "wa_template_access_hold_payment",
	"access_hold_lifted": "wa_template_access_hold_lifted",
	"moveout_clearance_request": "wa_template_moveout_clearance_request",
	"moveout_cleared": "wa_template_moveout_cleared",
	"moveout_override_notice": "wa_template_moveout_override_notice",
	"moveout_debt_transfer": "wa_template_moveout_debt_transfer",
	"ownership_change_submitted": "wa_template_ownership_change_submitted",
	"ownership_change_approved": "wa_template_ownership_change_approved",
	"new_owner_welcome": "wa_template_new_owner_welcome",
	"owner_changed_tenant_notice": "wa_template_owner_changed_tenant",
	"new_notice": "wa_template_new_notice",
}

# Not sent any more (the templates are retired): their setting may stay empty without anyone needing a warning.
RETIRED_KEYS = ("verification_prompt", "household_invite")
SUPPRESSED = "Suppressed (notifications disabled)"
DUE_SOON_DAYS = 3
OVERDUE_REPEAT_DAYS = 7
ONCE = 3650
ISSUE_STATUSES = ("Resolved", "Closed")
OFFICE_ISSUE_PREFIX = "Unverified WhatsApp number needs review"  # internal issues, see verification._alert_office


def wa_id(mobile: str) -> str:
	digits = "".join(ch for ch in (mobile or "") if ch.isdigit())
	return "234" + digits[1:] if len(digits) == 11 and digits.startswith("0") else digits


def clean(value) -> str:
	"""Template variables can't contain newlines, tabs or runs of spaces."""
	return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def money(amount, currency="NGN") -> str:
	return naira(amount)


def template_name(company, key: str):
	field = SETTING_FIELDS.get(key)  # e.g. general announcements have no template by design
	if not company or not field:
		return None
	return (get_setting(company, field) or "").strip() or None


def no_template_reason(key: str) -> str:
	return f"no template set for {key.replace('_', ' ')}"


def template_missing(company, key: str) -> bool:
	"""A message that is sent with a WhatsApp template, whose template is not named in Estate Settings. Never on an
	email-only site (spec 5): there, no message has a template to miss."""
	from estate_ops.whatsapp import channel

	return channel.enabled() and bool(SETTING_FIELDS.get(key)) and key not in RETIRED_KEYS and not template_name(company, key)


def messages_without_template(company) -> list:
	"""[(key, Estate Settings field label)] for every message the estate sends that has no template named."""
	meta = frappe.get_meta("Estate Settings")
	return [(key, meta.get_label(field) or field) for key, field in SETTING_FIELDS.items() if template_missing(company, key)]


def enabled(company) -> bool:
	return bool(company and int(get_setting(company, "notifications_enabled") or 0))


# --- the messaging principle (spec 9a) -------------------------------------------------------
# Bulk (one action, many accounts) and automated sends are held while the master switch is off; one staff
# or resident action on one account is not. A Data Import never sends anything, switch on or off.


def never_send() -> bool:
	return bool(frappe.flags.in_import or frappe.flags.in_patch or frappe.flags.in_migrate)


def is_bulk() -> bool:
	"""Inside a bulk or scheduled run (marked with `bulk()`), or a desk bulk action on many records."""
	if frappe.flags.estate_bulk:
		return True
	job = getattr(frappe.local, "job", None)
	if job and str(job.get("method") or "").endswith("_bulk_action"):
		return True
	request = getattr(frappe.local, "request", None)
	path = getattr(request, "path", "") or ""
	return "bulk_update" in path or "bulk_update" in str((getattr(frappe.local, "form_dict", None) or {}).get("cmd") or "")


@contextmanager
def bulk(on=True):
	before = frappe.flags.estate_bulk
	frappe.flags.estate_bulk = bool(on) or before
	try:
		yield
	finally:
		frappe.flags.estate_bulk = before


def is_former(contact) -> bool:
	return bool(contact) and frappe.db.get_value("Contact", contact, "estate_resident_status") == "Former Resident"


def _already_sent(key, reference_name, channel, within_days):
	if within_days is None or not reference_name:
		return False
	row = {"template_key": key, "reference_name": reference_name, "channel": channel, "creation": [">=", add_days(now_datetime(), -within_days)]}
	# A message not sent for want of opt-in counts as dealt with: it is never sent later.
	return bool(
		frappe.db.exists("Estate Notification Log", {**row, "status": "Sent"})
		or frappe.db.exists("Estate Notification Log", {**row, "status": "Skipped", "detail": optin.NOT_OPTED_IN})
	)


def _log(key, status, channel, reference, contact, detail=None, message_id=None):
	"""One Estate Notification Log row. `message_id` is the wamid Meta gave a WhatsApp send, so its delivery status (sent, delivered,
	read, failed, with the error code and title) can be matched to this row later (whatsapp/delivery.py)."""
	try:
		frappe.get_doc(
			{
				"doctype": "Estate Notification Log",
				"template_key": key,
				"channel": channel,
				"status": status,
				"reference_doctype": reference[0] if reference else None,
				"reference_name": reference[1] if reference else None,
				"contact": contact,
				"detail": detail,
				"message_id": message_id,
			}
		).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Estate Notification Log insert failed", message=f"{key} {reference}")


def _real_email(email):
	if not email:
		return None
	from estate_ops.email_filter import is_placeholder_email

	return None if is_placeholder_email(email) else email


def send(
	key, company, contact, params, *, dual=False, auto=True, button_params=None, quick_replies=None,
	subject=None, email_body=None, attachments=None, reference=None, dedupe_days=None,
):
	"""Send one notification. Returns {"whatsapp": status, "email": status} where status
	is "sent", "failed", "duplicate", "none" (channel unavailable) or "suppressed".

	`dual`: WhatsApp template AND email copy; otherwise WhatsApp first, email only as a
	fallback. `auto=False`: one person's action on one account, sent with the switch off unless it
	is part of a bulk or scheduled run.
	`attachments`: callable returning [{"fname", "fcontent"}], run only if an email is
	really sent. `dedupe_days`: per channel, skip if already sent within that window."""
	ref_name = reference[1] if reference else None
	result = {"whatsapp": "none", "email": "none"}

	if never_send():
		_log(key, SUPPRESSED, None, reference, contact, "data import")
		return {"whatsapp": "suppressed", "email": "suppressed"}
	from estate_ops.licensing import enforce

	if enforce.notices_stopped():  # ESTAVO licence on hold: no notices at all (spec 9.2)
		_log(key, SUPPRESSED, None, reference, contact, enforce.NOTICES_STOPPED_REASON)
		return {"whatsapp": "suppressed", "email": "suppressed"}
	auto = auto or is_bulk()
	if auto and not enabled(company):
		if template_missing(company, key):  # whatever the switch says, a missing template is always on record, with its reason
			_log(key, "Skipped", "WhatsApp", reference, contact, no_template_reason(key))
		else:
			_log(key, SUPPRESSED, None, reference, contact)  # dropped, not queued: nothing is sent later when the switch goes on
		return {"whatsapp": "suppressed", "email": "suppressed"}
	if is_former(contact):
		_log(key, "Skipped", None, reference, contact, "former resident")
		return result

	email, mobile = (frappe.db.get_value("Contact", contact, ["email_id", "mobile_no"]) or (None, None)) if contact else (None, None)
	from estate_ops.whatsapp import channel

	wa_on = channel.enabled()  # an email-only site: no WhatsApp at all, and nothing logged as missing (spec 5)
	template = template_name(company, key) if wa_on else None

	# --- WhatsApp
	held = False
	missing = template_missing(company, key)
	if missing:
		_log(key, "Skipped", "WhatsApp", reference, contact, no_template_reason(key))
	if template and mobile:
		if _already_sent(key, ref_name, "WhatsApp", dedupe_days):
			result["whatsapp"] = "duplicate"
		elif not optin.is_opted_in(contact):
			_log(key, "Skipped", "WhatsApp", reference, contact, optin.NOT_OPTED_IN)
			held = True  # "none": the email below is sent where there is one
		else:
			try:
				extra = {}
				if button_params:
					extra["button_params"] = button_params
				if quick_replies:
					extra["quick_replies"] = quick_replies
				response = client.send_template_message(wa_id(mobile), template, [clean(p) for p in params], **extra)
				_log(key, "Sent", "WhatsApp", reference, contact, template, message_id=delivery.message_id_of(response))
				result["whatsapp"] = "sent"
			except Exception:
				frappe.log_error(title=f"WhatsApp template {key} not delivered", message=f"{reference} / {template}")
				_log(key, "Failed", "WhatsApp", reference, contact, template)
				result["whatsapp"] = "failed"

	# --- Email (copy, or fallback)
	real_email = _real_email(email)
	wanted = real_email and email_body and (dual or result["whatsapp"] in ("none", "failed"))
	if wanted:
		if _already_sent(key, ref_name, "Email", dedupe_days):
			result["email"] = "duplicate"
		else:
			try:
				mail = {"recipients": [real_email], "subject": subject, "message": email_body}
				if attachments:
					try:
						mail["attachments"] = attachments()
					except Exception:
						frappe.log_error(title=f"Attachment for {key} failed; sending without", message=f"{reference}")
				if frappe.flags.estavo_hold_receipt:
					mail["now"] = True  # a receipt during hold: sent at once (the queue's flush job is muted on hold)
				frappe.sendmail(**mail)
				_log(key, "Sent", "Email", reference, contact, "dual copy" if dual else "fallback")
				result["email"] = "sent"
			except Exception:
				frappe.log_error(title=f"Email {key} not sent", message=f"{reference}")
				_log(key, "Failed", "Email", reference, contact)
				result["email"] = "failed"

	if result["whatsapp"] == "none" and result["email"] == "none" and not held and not missing:
		_log(key, "Skipped", None, reference, contact, "no approved template / mobile and no usable email")
	return result


def send_staff_email(key, company, recipients, subject, body, reference=None, alert=False):
	"""An email to Estate Administrator(s). Held back by the master switch like every other
	automatic message (spec decision); logged as Suppressed in that case."""
	recipients = [r for r in (_real_email(x) for x in recipients or []) if r]
	if never_send() or (not alert and not enabled(company)):  # `alert`: a staff alert, sent with the switch off
		_log(key, SUPPRESSED, "Email", reference, ", ".join(recipients) or None)
		return "suppressed"
	if not recipients:
		_log(key, "Skipped", None, reference, None, "no Estate Administrator with an email address")
		return "none"
	try:
		frappe.sendmail(recipients=recipients, subject=subject, message=body)
		_log(key, "Sent", "Email", reference, ", ".join(recipients))
		return "sent"
	except Exception:
		frappe.log_error(title=f"Staff email {key} not sent")
		_log(key, "Failed", "Email", reference, ", ".join(recipients))
		return "failed"


def _html(*lines) -> str:
	return "".join(f"<p>{escape_html(line)}</p>" for line in lines if line)


# -- recipients ----------------------------------------------------------------------


def customer_recipient(customer):
	"""(contact, company) a Customer's billing messages go to: the Primary Resident of
	the unit they occupy (occupant-billed; an owner-occupier's one account too), else
	the Building owner contact (owner-billed). Household/Staff are never returned.
	(None, None) for a moved-out Customer or a Former Resident."""
	if not customer or frappe.db.get_value("Customer", customer, "moved_out"):
		return None, None
	row = frappe.db.sql(
		"""
		select uo.contact, u.company
		from `tabUnit Occupant` uo join `tabUnit` u on u.name = uo.parent
		where uo.parenttype = 'Unit' and uo.customer = %(c)s and uo.is_primary = 1
			and (uo.active_from is null or uo.active_from <= %(t)s)
			and (uo.active_to is null or uo.active_to >= %(t)s)
		limit 1
		""",
		{"c": customer, "t": today()},
		as_dict=True,
	)
	if row and not is_former(row[0].contact):
		return row[0].contact, row[0].company
	from estate_ops.utils.ownership import owned

	for row in owned(customer=customer):
		if row.contact and not is_former(row.contact):
			return row.contact, row.company
	return None, None


def billing_recipients(customer):
	"""[(contact, company)] for billing notices (pre-due, overdue, suspended, restored,
	credit-low, LAWMA): the Primary Resident AND the Deputy, else the Building owner.
	Household/Staff never; Former Residents never."""
	if not customer or frappe.db.get_value("Customer", customer, "moved_out"):
		return []
	rows = frappe.db.sql(
		"""
		select uo.contact, u.company
		from `tabUnit Occupant` uo join `tabUnit` u on u.name = uo.parent
		where uo.parenttype = 'Unit' and uo.customer = %(c)s and uo.role in ('Primary Resident', 'Deputy')
			and (uo.active_from is null or uo.active_from <= %(t)s)
			and (uo.active_to is null or uo.active_to >= %(t)s)
		order by uo.is_primary desc
		""",
		{"c": customer, "t": today()},
		as_dict=True,
	)
	out = [(r.contact, r.company) for r in rows if not is_former(r.contact)]
	if out:
		return out
	contact, company = customer_recipient(customer)
	return [(contact, company)] if contact else []


def primary_residents(company):
	"""Distinct current Primary Resident contacts of an estate."""
	return frappe.db.sql_list(
		"""
		select distinct uo.contact
		from `tabUnit Occupant` uo join `tabUnit` u on u.name = uo.parent
		where uo.parenttype = 'Unit' and u.company = %(c)s and uo.is_primary = 1
			and (uo.active_from is null or uo.active_from <= %(t)s)
			and (uo.active_to is null or uo.active_to >= %(t)s)
		""",
		{"c": company, "t": today()},
	)


# -- event handlers (enqueued after commit so a send never slows or breaks the save) --


def _enqueue(method, **kwargs):
	if never_send():
		return
	frappe.enqueue("estate_ops.whatsapp.notify.run_queued", enqueue_after_commit=True, task=method, bulk_run=is_bulk(), payload=kwargs)


def run_queued(task: str, bulk_run: bool, payload: dict):
	with bulk(bulk_run):
		globals()[task](**payload)


def on_invoice_submit(doc, method=None):
	if not doc.get("is_return"):
		_enqueue("send_invoice_issued", invoice=doc.name)


def on_payment_submit(doc, method=None):
	if doc.party_type == "Customer" and doc.payment_type == "Receive":
		_enqueue("send_payment_receipt", payment=doc.name)


def on_issue_update(doc, method=None):
	if doc.status in ISSUE_STATUSES and doc.has_value_changed("status") and not (doc.subject or "").startswith(OFFICE_ISSUE_PREFIX):
		_enqueue("send_issue_update", issue=doc.name)


def send_invoice_issued(invoice):
	from estate_ops.portal import documents

	inv = frappe.get_doc("Sales Invoice", invoice)
	contact, company = customer_recipient(inv.customer)
	if not contact or inv.docstatus != 1 or (inv.outstanding_amount or 0) <= 0:
		return None
	amount, due = money(inv.grand_total, inv.currency), formatdate(inv.due_date or inv.posting_date, "d MMM yyyy")
	return send(
		"invoice_issued", company, contact, [inv.name, amount, due], dual=True,
		subject=f"New invoice {inv.name}",
		email_body=_html(f"A new invoice {inv.name} for {amount} has been issued on your account. Payment is due on {due}.", f"View and pay it here: {branding.portal_url()}/my-estate/pay", "The invoice is attached."),
		attachments=lambda: [{"fname": f"{inv.name}.pdf", "fcontent": documents.invoice_pdf_bytes(inv.name)}],
		reference=("Sales Invoice", inv.name), dedupe_days=ONCE, auto=False,
	)


def send_payment_receipt(payment):
	from estate_ops.portal import documents

	pe = frappe.get_doc("Payment Entry", payment)
	contact, company = customer_recipient(pe.party)
	if not contact or pe.docstatus != 1:
		return None
	# an online payment's receipt states the amount paid, not the total transferred (which includes the processing fee)
	paid = frappe.db.get_value("Gateway Transaction", pe.gateway_transaction, "net_amount") if pe.get("gateway_transaction") else None
	refs = documents.payment_references(pe)
	ref = documents.reference_text(refs)  # an online payment: "<prefix>-... (Paystack REF...)", so the payer has both ids
	amount, date = money(paid if paid else pe.paid_amount, pe.paid_from_account_currency), formatdate(pe.posting_date, "d MMM yyyy")
	from estate_ops.licensing import enforce

	with enforce.receipt_on_hold():  # the one notice that still goes out during a licence hold (spec 9.2)
		return _send_receipt(pe, company, contact, amount, date, ref)


def _send_receipt(pe, company, contact, amount, date, ref):
	from estate_ops.portal import documents

	return send(
		"payment_receipt", company, contact, [amount, date, ref], dual=True, button_params=[pe.name],
		subject=f"Payment received: {ref}",
		email_body=_html(f"We have recorded your payment of {amount} on {date}, reference {ref}. Thank you.", f"View your receipt: {branding.portal_url()}/my-estate/receipt/{pe.name}", "The receipt is attached."),
		attachments=lambda: [{"fname": f"Receipt-{pe.name}.pdf", "fcontent": documents.receipt_pdf_bytes(pe.name)}],
		reference=("Payment Entry", pe.name), dedupe_days=ONCE, auto=False,
	)


def issue_link(issue) -> str:
	"""A token link (7 days, no session) that opens only this issue."""
	from estate_ops.portal import issuelink

	return issuelink.url(issue)


def send_issue_update(issue):
	"""Staff marked it Resolved/Closed. The link rides in {{2}} of estavo_issue_update."""
	doc = frappe.get_doc("Issue", issue)
	if doc.status not in ISSUE_STATUSES or not doc.contact:
		return None
	company = (customer_recipient(doc.customer)[1] if doc.customer else None) or doc.get("company")
	status = f"{doc.status}. You can confirm or reopen it here: {issue_link(doc.name)}" if doc.status == "Resolved" else doc.status
	return send(
		"issue_update", company, doc.contact, [doc.name, status],
		subject=f"Update on your report {doc.name}",
		email_body=_html(f"Your report {doc.name} is now {doc.status}.", f"View it, confirm or reopen it: {issue_link(doc.name)}", "If anything is still wrong, reply to this message or contact the estate office."),
		reference=("Issue", f"{doc.name}:{doc.status}"), auto=False,
	)


def send_issue_reply(issue, communication):
	"""A staff reply from the desk: estavo_issue_update on WhatsApp, with the link to the
	conversation in {{2}}. Email fallback. An automatic notice: held by the master switch."""
	doc = frappe.get_doc("Issue", issue)
	if not doc.contact or (doc.subject or "").startswith(OFFICE_ISSUE_PREFIX):
		return None
	company = (customer_recipient(doc.customer)[1] if doc.customer else None) or doc.get("company")
	return send(
		"issue_update", company, doc.contact, [doc.name, f"Replied. Read the reply here: {issue_link(doc.name)}"],
		subject=f"Reply to your report {doc.name}",
		email_body=_html(f"The estate office has replied to your report {doc.name}.", f"Read it and answer here: {issue_link(doc.name)}"),
		reference=("Issue", f"{doc.name}:reply:{communication}"), auto=False,
	)


def send_payment_reminders():
	"""Daily. Invoices falling due within DUE_SOON_DAYS get one reminder; overdue
	invoices get one every OVERDUE_REPEAT_DAYS days until paid."""
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"docstatus": 1, "outstanding_amount": [">", 0], "is_return": 0, "due_date": ["<=", add_days(today(), DUE_SOON_DAYS)]},
		fields=["name", "customer", "due_date", "outstanding_amount", "currency", "unit"],
	)
	from estate_ops.billing import transfers

	for owner in frappe.get_all("Move Out Request", filters={"debt_journal_entry": ["is", "set"]}, pluck="debt_owner", distinct=True):
		invoices += [frappe._dict(name=d.name, customer=owner, due_date=d.due_date, outstanding_amount=d.outstanding_amount,
			currency="NGN", unit=d.unit, doctype="Journal Entry") for d in transfers.open_debts(owner)
			if d.due_date <= getdate(add_days(today(), DUE_SOON_DAYS))]
	from estate_ops.portal import documents

	for inv in invoices:
		# Occupants are reminded by the account reminders (billing/reminders.py); this job
		# covers invoices to someone who is not the occupant of the unit (the landlord).
		if inv.unit and frappe.db.get_value("Unit", inv.unit, "occupant") == inv.customer:
			continue
		contact, company = customer_recipient(inv.customer)
		if not contact:
			continue
		overdue = getdate(inv.due_date) < getdate(today())
		amount, due = money(inv.outstanding_amount, inv.currency), formatdate(inv.due_date, "d MMM yyyy")
		try:
			send(
				"payment_reminder", company, contact, [inv.name, amount, due], dual=True,
				subject=f"Payment reminder: invoice {inv.name}",
				email_body=_html(f"Invoice {inv.name} has a due date of {due} and {amount} is still unpaid.", f"Pay online: {branding.portal_url()}/my-estate/pay", "The invoice is attached."),
				attachments=None if inv.get("doctype") == "Journal Entry" else lambda name=inv.name: [{"fname": f"{name}.pdf", "fcontent": documents.invoice_pdf_bytes(name)}],
				reference=(inv.get("doctype") or "Sales Invoice", f"{inv.name}:{'overdue' if overdue else 'soon'}"),
				dedupe_days=OVERDUE_REPEAT_DAYS if overdue else ONCE,
			)
		except Exception:
			frappe.log_error(title="Payment reminder failed", message=inv.name)
	frappe.db.commit()


def _statement_recipients(month_start, month_end):
	"""(contact, customer, company): every Primary Resident, plus each landlord with
	owner-billed activity in the month or an outstanding owner-billed balance."""
	from estate_ops.billing import transfers

	rows = frappe.db.sql(
		"""
		select uo.contact, uo.customer, u.company
		from `tabUnit Occupant` uo join `tabUnit` u on u.name = uo.parent
		where uo.parenttype = 'Unit' and uo.is_primary = 1 and uo.customer is not null
			and (uo.active_from is null or uo.active_from <= %(t)s)
			and (uo.active_to is null or uo.active_to >= %(t)s)
		""",
		{"t": today()},
		as_dict=True,
	)
	out, seen = [(r.contact, r.customer, r.company) for r in rows], {r.customer for r in rows}
	from estate_ops.utils.ownership import owned

	for b in [frappe._dict(owner_customer=r.customer, owner_contact=r.contact, company=r.company) for r in owned() if r.customer and r.contact]:
		if b.owner_customer in seen:
			continue
		active = frappe.db.exists("Sales Invoice", {"customer": b.owner_customer, "docstatus": 1, "posting_date": ["between", [month_start, month_end]]}) or frappe.db.exists(
			"Payment Entry", {"party_type": "Customer", "party": b.owner_customer, "docstatus": 1, "posting_date": ["between", [month_start, month_end]]}
		) or frappe.db.exists("Sales Invoice", {"customer": b.owner_customer, "docstatus": 1, "outstanding_amount": [">", 0]}
		) or transfers.open_debts(b.owner_customer)
		if active:
			seen.add(b.owner_customer)
			out.append((b.owner_contact, b.owner_customer, b.company))
	return out


def send_monthly_statements():
	"""Monthly (hooks.py). One notice per account for the month just ended."""
	from estate_ops.portal import documents

	month_start = add_months(getdate(today()).replace(day=1), -1)
	month_end = add_days(getdate(today()).replace(day=1), -1)
	label, stamp = formatdate(month_start, "MMMM yyyy"), formatdate(month_start, "yyyy-MM")
	for contact, customer, company in _statement_recipients(month_start, month_end):
		try:
			send(
				"monthly_statement", company, contact, [label], dual=True,
				subject=f"Your {label} statement is available",
				email_body=_html(f"Your statement for {label} is now available.", f"View it here: {branding.portal_url()}/my-estate/statement", "The statement is attached."),
				attachments=lambda c=customer: [{"fname": f"Statement-{label}.pdf", "fcontent": documents.statement_pdf_bytes(c, month_start, month_end)}],
				reference=("Customer", f"{customer}:{stamp}"), dedupe_days=ONCE,
			)
		except Exception:
			frappe.log_error(title="Monthly statement notice failed", message=customer)
	frappe.db.commit()


def in_session_window(contact) -> bool:
	"""True if this person messaged the estate line in the last 24 hours (free text allowed)."""
	return bool(frappe.db.exists("WhatsApp Message Log", {"contact": contact, "creation": [">", add_days(now_datetime(), -1)]}))


def role_change_text(address, role, explanation) -> str:
	return f"Estate update: your role for {address} is now {role}. {explanation} Reply HELP to see what you can do."


def send_role_change(company, contact, address, role, explanation, reference=None):
	"""Tell someone their role changed (Deputy appointed/removed, Primary Resident changed).
	Free text only inside the 24-hour window; otherwise the estavo_role_change template;
	email if neither is possible. Set off by a person, so not held by the master switch."""
	if not contact or is_former(contact):
		return "none"
	text = role_change_text(address, role, explanation)
	mobile = frappe.db.get_value("Contact", contact, "mobile_no")
	if mobile and in_session_window(contact) and optin.is_opted_in(contact):
		try:
			response = client.send_text_message(wa_id(mobile), text)
			_log("role_change", "Sent", "WhatsApp", reference, contact, "free text (24h window)", message_id=delivery.message_id_of(response))
			return "whatsapp"
		except Exception:
			frappe.log_error(title="role_change free text not delivered", message=f"{reference}")
			_log("role_change", "Failed", "WhatsApp", reference, contact, "free text")
	result = send(
		"role_change", company, contact, [address, role, explanation], auto=False,
		subject=f"Your role at {branding.estate_name()} has changed", email_body=_html(text), reference=reference,
	)
	return "whatsapp" if result["whatsapp"] == "sent" else "email" if result["email"] == "sent" else "none"


def send_person_notice(key, company, contact, params, subject, text, reference=None):
	"""A notice about something a person did (e.g. an access hold): template, else email. Not held by the master switch."""
	if not contact or is_former(contact):
		return {"whatsapp": "none", "email": "none"}
	return send(key, company, contact, params, auto=False, subject=subject, email_body=_html(text), reference=reference)


def enqueue_role_change(company, contact, address, role, explanation, reference=None):
	_enqueue("send_role_change", company=company, contact=contact, address=address, role=role, explanation=explanation, reference=reference)


def _require_manager():
	if not {"Estate Administrator", "System Manager"} & set(frappe.get_roles()):
		frappe.throw("This is an Estate Administrator action.", frappe.PermissionError)


@frappe.whitelist()
def send_levy_notice(company: str, levy: str, amount: str, invoice_date: str):
	"""Estate Administrator action (or call it from a Levy Run): tell every current Primary
	Resident that a levy has been approved. WhatsApp template first, email fallback.
	Factual and informational, never promotional."""
	_require_manager()
	levy, amount, invoice_date = clean(levy), clean(amount), clean(invoice_date)
	if not (levy and amount and invoice_date):
		frappe.throw("Levy, amount per unit and invoice date are all required.")
	stamp = frappe.generate_hash(length=10)
	counts = {}
	for contact in primary_residents(company):
		result = send(
			"levy_notice", company, contact, [levy, amount, invoice_date],
			subject=f"New levy approved: {levy}",
			email_body=_html(f"A new levy has been approved for your estate: {levy}, at {amount} per unit. It will be invoiced on {invoice_date}.", "For questions, please contact the estate office."),
			reference=("Company", f"{company}:{stamp}"),
		)
		channel = "suppressed" if result["whatsapp"] == "suppressed" else "whatsapp" if result["whatsapp"] == "sent" else "email" if result["email"] == "sent" else "none"
		counts[channel] = counts.get(channel, 0) + 1
	return counts


def recent_notices(company, limit=5):
	"""The banners shown to everyone on My Estate: published ones only. Announcements are on the Notices page."""
	if not company:
		return []
	return frappe.get_all(
		"Estate Notice", filters={"company": company, "type": "Banner", "status": "Published"}, fields=["subject", "detail", "posted_on"],
		order_by="posted_on desc", limit=limit,
	)
