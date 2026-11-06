"""Outbound notifications by approved WhatsApp template, with email fallback.

Each message type has one Estate Settings field holding the name of its approved
WhatsApp template (docs/whatsapp-templates.md). While that field is blank (the
template isn't approved yet) the message goes by email instead. A message with
neither a template nor a real email address is logged as Skipped, never raised:
a notification problem must not break an invoice, payment or issue save.

Every attempt is recorded in Estate Notification Log, which also provides the
de-duplication the scheduled reminders need.
"""

import re

import frappe
from frappe.utils import add_days, add_months, escape_html, fmt_money, formatdate, getdate, now_datetime, today

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting
from estate_ops.whatsapp import client

PORTAL = "https://portal.kingsbayestate.com.ng"

# key -> Estate Settings field holding the approved template name.
SETTING_FIELDS = {
	"verification_prompt": "wa_template_verification_prompt",
	"household_invite": "wa_template_household_invite",
	"invoice_issued": "wa_template_invoice_issued",
	"payment_receipt": "wa_template_payment_receipt",
	"payment_reminder": "wa_template_payment_reminder",
	"landlord_escalation": "owner_escalation_template",
	"issue_update": "wa_template_issue_update",
	"monthly_statement": "wa_template_monthly_statement",
	"announcement": "wa_template_announcement",
}

DUE_SOON_DAYS = 3
OVERDUE_REPEAT_DAYS = 7
ISSUE_STATUSES = ("Resolved", "Closed")
OFFICE_ISSUE_PREFIX = "Unverified WhatsApp number needs review"  # internal issues, see verification._alert_office


def wa_id(mobile: str) -> str:
	digits = "".join(ch for ch in (mobile or "") if ch.isdigit())
	return "234" + digits[1:] if len(digits) == 11 and digits.startswith("0") else digits


def clean(value) -> str:
	"""Template variables can't contain newlines, tabs or runs of spaces."""
	return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def money(amount, currency="NGN") -> str:
	return fmt_money(amount, currency=currency)


def template_name(company, key: str):
	return (get_setting(company, SETTING_FIELDS[key]) or "").strip() or None if company else None


def _recorded(key, reference_name, within_days):
	filters = {"template_key": key, "reference_name": reference_name, "channel": ["!=", "Skipped"]}
	if within_days is not None:
		filters["creation"] = [">=", add_days(now_datetime(), -within_days)]
	return bool(frappe.db.exists("Estate Notification Log", filters))


def _log(key, channel, reference, contact, detail=None):
	frappe.get_doc(
		{
			"doctype": "Estate Notification Log",
			"template_key": key,
			"channel": channel,
			"reference_doctype": reference[0] if reference else None,
			"reference_name": reference[1] if reference else None,
			"contact": contact,
			"detail": detail,
		}
	).insert(ignore_permissions=True)


def send(key, company, contact, params, *, button_params=None, subject=None, email_body=None, reference=None, dedupe_days=None):
	"""Send one notification. WhatsApp by approved template if configured, else
	(or if that fails) email. Returns "whatsapp", "email", "skipped" or "duplicate".

	`dedupe_days`: skip if this key+reference was already sent within that many
	days (None = no de-duplication)."""
	if reference and dedupe_days is not None and _recorded(key, reference[1], dedupe_days):
		return "duplicate"

	email, mobile = (frappe.db.get_value("Contact", contact, ["email_id", "mobile_no"]) or (None, None)) if contact else (None, None)
	template = template_name(company, key)

	if template and mobile:
		try:
			if button_params:
				client.send_template_message(wa_id(mobile), template, [clean(p) for p in params], button_params=button_params)
			else:
				client.send_template_message(wa_id(mobile), template, [clean(p) for p in params])
			_log(key, "WhatsApp", reference, contact, template)
			return "whatsapp"
		except Exception:
			frappe.log_error(title=f"WhatsApp template {key} not delivered", message=f"{reference} / {template}")

	if email and email_body:
		from estate_ops.email_filter import is_placeholder_email

		if not is_placeholder_email(email):
			frappe.sendmail(recipients=[email], subject=subject, message=email_body)
			_log(key, "Email", reference, contact, "no approved template" if not template else "WhatsApp failed")
			return "email"

	_log(key, "Skipped", reference, contact, "no approved template and no usable email" if not template else "WhatsApp failed, no usable email")
	return "skipped"


def _html(*lines) -> str:
	return "".join(f"<p>{escape_html(line)}</p>" for line in lines if line)


# -- recipients ----------------------------------------------------------------------


def customer_recipient(customer):
	"""(contact, company) a Customer's messages go to: the Primary Resident of the unit
	they occupy, else the Building owner contact for a landlord Customer. (None, None)
	when nobody is reachable (e.g. a Former Resident)."""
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
	if row:
		return row[0].contact, row[0].company
	building = frappe.db.get_value("Building", {"owner_customer": customer}, ["owner_contact", "company"], as_dict=True)
	if building and building.owner_contact:
		return building.owner_contact, building.company
	return None, None


# -- event handlers (enqueued after commit so a send never slows or breaks the save) --


def _enqueue(method, **kwargs):
	frappe.enqueue(f"estate_ops.whatsapp.notify.{method}", enqueue_after_commit=True, **kwargs)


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
	inv = frappe.get_doc("Sales Invoice", invoice)
	contact, company = customer_recipient(inv.customer)
	if not contact or inv.docstatus != 1 or (inv.outstanding_amount or 0) <= 0:
		return None
	amount, due = money(inv.grand_total, inv.currency), formatdate(inv.due_date or inv.posting_date, "d MMM yyyy")
	return send(
		"invoice_issued", company, contact, [inv.name, amount, due],
		subject=f"New invoice {inv.name}",
		email_body=_html(f"A new invoice {inv.name} for {amount} has been issued. It is due on {due}.", f"Pay online: {PORTAL}/my-estate/pay"),
		reference=("Sales Invoice", inv.name), dedupe_days=3650,
	)


def send_payment_receipt(payment):
	pe = frappe.get_doc("Payment Entry", payment)
	contact, company = customer_recipient(pe.party)
	if not contact or pe.docstatus != 1:
		return None
	amount, date, ref = money(pe.paid_amount, pe.paid_from_account_currency), formatdate(pe.posting_date, "d MMM yyyy"), pe.reference_no or pe.name
	return send(
		"payment_receipt", company, contact, [amount, date, ref], button_params=[pe.name],
		subject=f"Payment received: {ref}",
		email_body=_html(f"We have recorded your payment of {amount} on {date}. Reference: {ref}.", f"View your receipt: {PORTAL}/printview?doctype=Payment%20Entry&name={pe.name}"),
		reference=("Payment Entry", pe.name), dedupe_days=3650,
	)


def send_issue_update(issue):
	doc = frappe.get_doc("Issue", issue)
	if doc.status not in ISSUE_STATUSES or not doc.contact:
		return None
	company = doc.get("company") or (customer_recipient(doc.customer)[1] if doc.customer else None)
	return send(
		"issue_update", company, doc.contact, [doc.name, doc.status],
		subject=f"Update on your report {doc.name}",
		email_body=_html(f"Your report {doc.name} is now {doc.status}.", "If anything is still wrong, reply to this message or contact the estate office."),
		reference=("Issue", f"{doc.name}:{doc.status}"),
	)


def send_payment_reminders():
	"""Daily. Invoices falling due within DUE_SOON_DAYS get one reminder; overdue
	invoices get one every OVERDUE_REPEAT_DAYS days until paid."""
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"docstatus": 1, "outstanding_amount": [">", 0], "is_return": 0, "due_date": ["<=", add_days(today(), DUE_SOON_DAYS)]},
		fields=["name", "customer", "due_date", "outstanding_amount", "currency"],
	)
	for inv in invoices:
		contact, company = customer_recipient(inv.customer)
		if not contact:
			continue
		overdue = getdate(inv.due_date) < getdate(today())
		amount, due = money(inv.outstanding_amount, inv.currency), formatdate(inv.due_date, "d MMM yyyy")
		try:
			send(
				"payment_reminder", company, contact, [inv.name, amount, due],
				subject=f"Payment reminder: invoice {inv.name}",
				email_body=_html(f"Invoice {inv.name} has a due date of {due} and {amount} is still unpaid.", f"Pay online: {PORTAL}/my-estate/pay"),
				reference=("Sales Invoice", f"{inv.name}:{'overdue' if overdue else 'soon'}"),
				dedupe_days=OVERDUE_REPEAT_DAYS if overdue else 3650,
			)
		except Exception:
			frappe.log_error(title="Payment reminder failed", message=inv.name)
	frappe.db.commit()


def send_monthly_statements():
	"""Monthly (hooks.py). One notice per Primary Resident, for the month just ended."""
	month_start = add_months(getdate(today()).replace(day=1), -1)
	label, stamp = formatdate(month_start, "MMMM yyyy"), formatdate(month_start, "yyyy-MM")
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
	for row in rows:
		try:
			send(
				"monthly_statement", row.company, row.contact, [label],
				subject=f"Your {label} statement is available",
				email_body=_html(f"Your statement for {label} is now available.", f"View it here: {PORTAL}/my-estate"),
				reference=("Customer", f"{row.customer}:{stamp}"), dedupe_days=3650,
			)
		except Exception:
			frappe.log_error(title="Monthly statement notice failed", message=row.customer)
	frappe.db.commit()


@frappe.whitelist()
def send_announcement(company: str, subject: str, detail: str):
	"""Estate Manager action: an informational notice (e.g. a levy approved) to every
	current Primary Resident of the estate. Wording stays factual, never promotional."""
	if not {"Estate Manager", "System Manager"} & set(frappe.get_roles()):
		frappe.throw("Sending an estate announcement is an Estate Manager action.", frappe.PermissionError)
	subject, detail = clean(subject), clean(detail)
	if not subject or not detail:
		frappe.throw("Both a subject and the detail are required.")
	stamp = frappe.generate_hash(length=10)
	counts = {"whatsapp": 0, "email": 0, "skipped": 0}
	contacts = frappe.db.sql_list(
		"""
		select distinct uo.contact
		from `tabUnit Occupant` uo join `tabUnit` u on u.name = uo.parent
		where uo.parenttype = 'Unit' and u.company = %(c)s and uo.is_primary = 1
			and (uo.active_from is null or uo.active_from <= %(t)s)
			and (uo.active_to is null or uo.active_to >= %(t)s)
		""",
		{"c": company, "t": today()},
	)
	for contact in contacts:
		result = send(
			"announcement", company, contact, [subject, detail],
			subject=subject, email_body=_html(subject, detail), reference=("Company", f"{company}:{stamp}"),
		)
		counts[result if result in counts else "skipped"] += 1
	return counts


def send_verification_prompt(row):
	"""The 'Are you <name> of <unit>?' prompt by template, for a proactive prompt
	outside the 24h window (inbound-triggered prompts are in-window plain text
	and don't need it). `row` is a Unit Occupant row dict. Returns the channel."""
	company = frappe.db.get_value("Unit", row.unit, "company")
	first_name = frappe.db.get_value("Contact", row.contact, "first_name") or "there"
	return send(
		"verification_prompt", company, row.contact, [first_name, row.unit],
		reference=("Unit Occupant", row.name), dedupe_days=1,
	)


def send_household_invite(company, contact, adder_name, unit):
	"""ADD invitation to someone who hasn't messaged the estate yet. Returns True
	if a template was sent (no email fallback: ADD only collects a phone number)."""
	template = template_name(company, "household_invite")
	if not template:
		return False
	return send("household_invite", company, contact, [adder_name, unit], reference=("Contact", contact)) == "whatsapp"
