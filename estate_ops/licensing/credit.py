"""The prepaid subscription credit as the site sees it (licence wallet spec sections 3, 4 and 8).

estavo-hooks holds the credit. Every hour (and on demand) the site asks it for the balance and keeps the answer for a few days; the licence
state is computed from that answer (core.apply_credit: awaiting prepayment, grace, hold). If hooks cannot be reached the last answer stays,
and with none the site is never held: a platform fault must not stop an estate. When hooks has asked the client for a top-up (the 20th's
job), its Finance Office and President and the Master are told once for that month."""

import json

import frappe

from estate_ops.licensing import api

TTL = 3 * 24 * 3600  # an answer older than this is dropped (the hourly job renews it)
NOTIFIED = "estavo_topup_notified"  # the month whose request was last announced, kept in the site config


def snapshot() -> dict | None:
	return frappe.cache.get_value(api.CREDIT_KEY)


def refresh() -> dict | None:
	"""Ask estavo-hooks and keep the answer. Returns it, or None when hooks could not be reached (the last answer stays)."""
	from estate_ops.payments import hooks_client

	if not (api.payload() or {}).get("terms"):
		return None  # a licence from before plans has no credit
	try:
		out = hooks_client.call("GET", "/v1/wallet")
	except hooks_client.HooksError:
		frappe.log_error(title="The licence credit could not be read from estavo-hooks")
		return None
	snap = {k: out.get(k) for k in ("plan", "environment", "balance", "activated", "negative_since", "expected_monthly_charge", "target_balance",
	                                "required_prepayment", "prepaid", "topup_request", "transfer")}
	frappe.cache.set_value(api.CREDIT_KEY, snap, expires_in_sec=TTL)
	api.clear_cache()
	announce_topup(snap)
	return snap


def staff_recipients() -> list:
	users = {u for role in ("Finance Office", "Estate President") for u in frappe.get_all("Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent")}
	return sorted(u for u in users if u not in ("Administrator", "Guest") and frappe.db.get_value("User", u, "enabled"))


def announce_topup(snap: dict):
	"""Once per month: the client's staff are asked for the gap (an e-mail and a notice on the desk); the Master hears of it in the log."""
	from frappe.installer import update_site_config

	from estate_ops import master
	from estate_ops.licensing import enforce

	req = (snap or {}).get("topup_request")
	if not req or frappe.conf.get(NOTIFIED) == req["period"]:
		return
	update_site_config(NOTIFIED, req["period"])
	gap = f"₦{req['gap']:,.2f}"
	subject = "Please top up your ESTAVO prepaid subscription credit"
	body = (f"Your prepaid subscription credit will not cover next month by {gap}. Please add {gap} before the 1st so that nothing is paused. "
	        "Online payments from residents refill most of it automatically; this is only the part they did not cover. "
	        f"Top up by card at {frappe.utils.get_url(PAGE)}, or by bank transfer (contact Flexsource; the Master records it and no fee applies).")
	master.log_action("Top-up requested", target=req["period"], reason=body, details=json.dumps({"gap": req["gap"]}))
	users = staff_recipients()
	for user in users:  # the notice on the desk
		frappe.get_doc({"doctype": "Notification Log", "for_user": user, "type": "Alert", "subject": subject, "email_content": body}).insert(ignore_permissions=True)
	emails = [e for e in (frappe.db.get_value("User", u, "email") for u in users) if e and not e.endswith(".example")]
	if emails and not enforce.notices_stopped():
		from estate_ops import mailsetup

		frappe.sendmail(recipients=emails, sender=mailsetup.sender("billing"), subject=subject, message=body)


STATEMENT_NOTIFIED = "estavo_statement_notified"  # the latest month whose statement was e-mailed, kept in the site config


def issued_statements() -> list:
	from estate_ops.payments import hooks_client

	if not (api.payload() or {}).get("terms"):
		return []
	try:
		return hooks_client.call("GET", "/v1/statements").get("statements") or []
	except hooks_client.HooksError:
		return []


def announce_statements():
	"""Once per month: the client's staff are sent the statement (and the VAT invoice, when the month had charges) as PDFs, from billing@."""
	import datetime as dt

	from frappe.installer import update_site_config

	from estate_ops.licensing import enforce
	from estate_ops.payments import hooks_client

	last = frappe.conf.get(STATEMENT_NOTIFIED) or ""
	new = sorted((s for s in issued_statements() if s["period"] > last), key=lambda s: s["period"])
	if not new:
		return
	update_site_config(STATEMENT_NOTIFIED, new[-1]["period"])
	users = staff_recipients()
	emails = [e for e in (frappe.db.get_value("User", u, "email") for u in users) if e and not e.endswith(".example")]
	for s in new:
		subject = f"Your ESTAVO statement for {s['period']}" + (f" and VAT invoice {s['invoice_number']}" if s["invoice_number"] else "")
		body = f"Your prepaid subscription credit statement for {s['period']} is ready" + (f", with VAT invoice {s['invoice_number']}" if s["invoice_number"] else "") + f". You can also download it at {frappe.utils.get_url(PAGE)}."
		for user in users:
			frappe.get_doc({"doctype": "Notification Log", "for_user": user, "type": "Alert", "subject": subject, "email_content": body}).insert(ignore_permissions=True)
		if not emails or enforce.notices_stopped():
			continue
		attachments = []
		try:
			attachments.append({"fname": f"statement-{s['period']}.pdf", "fcontent": hooks_client.call_bytes(f"/v1/statements/{s['period']}/statement")})
			if s["invoice_number"]:
				attachments.append({"fname": f"{s['invoice_number']}.pdf", "fcontent": hooks_client.call_bytes(f"/v1/statements/{s['period']}/invoice")})
		except hooks_client.HooksError:
			pass  # the e-mail still goes, with the link
		from estate_ops import mailsetup

		frappe.sendmail(recipients=emails, sender=mailsetup.sender("billing"), subject=subject, message=body, attachments=attachments)


RECEIPT_NOTIFIED = "estavo_receipt_notified"  # the newest receipt (its RCT number) that was e-mailed, kept in the site config


def issued_receipts() -> list:
	from estate_ops.payments import hooks_client

	if not (api.payload() or {}).get("terms"):
		return []
	try:
		return hooks_client.call("GET", "/v1/receipts").get("receipts") or []
	except hooks_client.HooksError:
		return []


def announce_receipts():
	"""Each top-up gets a "Receipt for licence credit" (not a tax invoice), e-mailed once from billing@ to the Finance Office and President."""
	from frappe.installer import update_site_config

	from estate_ops.licensing import enforce
	from estate_ops.payments import hooks_client

	last = frappe.conf.get(RECEIPT_NOTIFIED) or ""
	new = sorted((r for r in issued_receipts() if r["number"] > last), key=lambda r: r["number"])  # RCT-<year>-<serial> sorts in issue order
	if not new:
		return
	update_site_config(RECEIPT_NOTIFIED, new[-1]["number"])
	users = staff_recipients()
	emails = [e for e in (frappe.db.get_value("User", u, "email") for u in users) if e and not e.endswith(".example")]
	for r in new:
		subject = f"Receipt for licence credit {r['number']}"
		if r.get("invoice_number"):
			subject = f"Receipt {r['number']} for invoice {r['invoice_number']}"
			body = (f"We have received ₦{r['amount']:,.2f} on {r['paid_on']} (reference {r['reference'] or '-'}) in payment of invoice {r['invoice_number']}. "
			        f"Thank you. You can download the receipt at {frappe.utils.get_url(PAGE)}.")
		else:
			body = (f"We have received ₦{r['amount']:,.2f} into your prepaid subscription credit on {r['paid_on']} (reference {r['reference'] or '-'}). "
			        f"Your credit is now ₦{r['balance_after']:,.2f}. This is a receipt, not a tax invoice. You can download it at {frappe.utils.get_url(PAGE)}.")
		if not emails or enforce.notices_stopped():
			continue
		try:
			attachments = [{"fname": f"{r['number']}.pdf", "fcontent": hooks_client.call_bytes(f"/v1/receipts/{r['number']}")}]
		except hooks_client.HooksError:
			attachments = []  # the e-mail still goes, with the link
		from estate_ops import mailsetup

		frappe.sendmail(recipients=emails, sender=mailsetup.sender("billing"), subject=subject, message=body, attachments=attachments)


INVOICE_NOTIFIED = "estavo_invoice_notified"  # the newest renewal or maintenance invoice (its number in hooks) that was e-mailed


def issued_invoices() -> list:
	from estate_ops.payments import hooks_client

	if not (api.payload() or {}).get("terms"):
		return []
	try:
		return hooks_client.call("GET", "/v1/invoices").get("invoices") or []
	except hooks_client.HooksError:
		return []


def announce_invoices():
	"""The renewal invoice (Annual) or the maintenance invoice (Own) is e-mailed once, as a PDF, to the Finance Office and President."""
	from frappe.installer import update_site_config

	from estate_ops.licensing import enforce
	from estate_ops.payments import hooks_client

	last = int(frappe.conf.get(INVOICE_NOTIFIED) or 0)
	new = sorted((i for i in issued_invoices() if i["id"] > last), key=lambda i: i["id"])
	if not new:
		return
	update_site_config(INVOICE_NOTIFIED, new[-1]["id"])
	users = staff_recipients()
	emails = [e for e in (frappe.db.get_value("User", u, "email") for u in users) if e and not e.endswith(".example")]
	for i in new:
		what = "renewal" if i["kind"] == "renewal" else "yearly maintenance"
		subject = f"{i['title']} {i['number']}: your ESTAVO {what}"
		body = (f"Your ESTAVO {what} invoice {i['number']} for ₦{i['gross']:,.2f} covers the period from {i['covers_from']}. "
		        f"Please pay it by bank transfer to Flexsource, quoting the invoice number. You can also download it at {frappe.utils.get_url(PAGE)}.")
		if not emails or enforce.notices_stopped():
			continue
		try:
			attachments = [{"fname": f"{i['number']}.pdf", "fcontent": hooks_client.call_bytes(f"/v1/invoices/{i['number']}")}]
		except hooks_client.HooksError:
			attachments = []
		from estate_ops import mailsetup

		frappe.sendmail(recipients=emails, sender=mailsetup.sender("billing"), subject=subject, message=body, attachments=attachments)


REMINDER_NOTIFIED = "estavo_invoice_reminders"  # "<invoice>:<stage>" keys already e-mailed (a list, in the site config)
STAGE_TEXT = {
	"d14": "falls due in 14 days", "d7": "falls due in 7 days", "d0": "falls due today: your term ends today",
	"grace": "was not paid by the end of your term: your licence grace has started. Staff tools are paused when the grace ends; residents are not affected",
}


def announce_reminders():
	"""An unpaid renewal or maintenance invoice is chased at 14 days, 7 days and on the day the term ends, then a notice that grace has
	started (Gabriel, 24 Dec): from billing@ to the Finance Office and President. Nothing is sent for an invoice that has been paid."""
	from frappe.installer import update_site_config

	from estate_ops.licensing import enforce

	sent = list(frappe.conf.get(REMINDER_NOTIFIED) or [])
	todo = [(i, st) for i in issued_invoices() if not i["paid"] for st in i.get("reminders") or [] if f"{i['number']}:{st}" not in sent]
	if not todo:
		return
	users = staff_recipients()
	emails = [e for e in (frappe.db.get_value("User", u, "email") for u in users) if e and not e.endswith(".example")]
	for i, stage in todo:
		sent.append(f"{i['number']}:{stage}")
		what = "renewal" if i["kind"] == "renewal" else "yearly maintenance"
		subject = f"Reminder: ESTAVO {what} invoice {i['number']}" + (" - grace has started" if stage == "grace" else "")
		body = (f"Your ESTAVO {what} invoice {i['number']} for ₦{i['gross']:,.2f} {STAGE_TEXT[stage]}. "
		        f"Pay it by card or bank transfer at {frappe.utils.get_url(PAGE)}, or by bank transfer to Flexsource quoting the invoice number. "
		        "If you have already paid, please ignore this message.")
		for user in users:
			frappe.get_doc({"doctype": "Notification Log", "for_user": user, "type": "Alert", "subject": subject, "email_content": body}).insert(ignore_permissions=True)
		if emails and not enforce.notices_stopped():
			from estate_ops import mailsetup

			frappe.sendmail(recipients=emails, sender=mailsetup.sender("billing"), subject=subject, message=body)
	update_site_config(REMINDER_NOTIFIED, sent[-200:])


def send_renewal_confirmation(kind: str, until: str, invoice: str = "", receipt: str = "", licence_serial: str = ""):
	"""After a paid renewal has been applied (ops/license.py renew-paid, through this client's own site): "Your licence is renewed until <date>"
	(Annual) or "Maintenance renewed until <date>" (Own), from billing@ to the Finance Office and the President, with the invoice and receipt
	numbers (Gabriel, 26 Dec). Notices are never sent while the site is on hold; a renewal ends the hold, but the check is kept."""
	from estate_ops import mailsetup
	from estate_ops.licensing import enforce

	own = kind == "perpetual"
	what = "Maintenance" if own else "Your licence"
	subject = f"{what} renewed until {until}" if own else f"Your licence is renewed until {until}"
	lines = [f"{subject}.", ""]
	if invoice:
		lines.append(f"Invoice: {invoice}")
	if receipt:
		lines.append(f"Receipt: {receipt}")
	lines += ["", f"Your invoices, receipts and statements are on {frappe.utils.get_url(PAGE)}. Thank you."]
	body = "\n".join(lines)
	users = staff_recipients()
	for user in users:
		frappe.get_doc({"doctype": "Notification Log", "for_user": user, "type": "Alert", "subject": subject, "email_content": body}).insert(ignore_permissions=True)
	emails = [e for e in (frappe.db.get_value("User", u, "email") for u in users) if e and not e.endswith(".example")]
	sent = bool(emails) and not enforce.notices_stopped()
	if sent:
		frappe.sendmail(recipients=emails, sender=mailsetup.sender("billing"), subject=subject, message=body.replace("\n", "<br>"), now=True)
	frappe.db.commit()
	return {"subject": subject, "notified": len(users), "emailed": len(emails) if sent else 0}


def hourly():
	refresh()
	announce_statements()
	announce_receipts()
	announce_invoices()
	announce_reminders()


# -- the staff's page: see the prepaid subscription credit, top it up by card (spec 8; Gabriel, 23 Dec) -----------------------
PAGE = "/subscription-credit"
TOPUP_ROLES = ("Finance Office", "Estate President")  # the client's people who may see and top up the credit (and the Master, System Manager)


def require_staff():
	from estate_ops import master

	if master.is_master_session():
		return
	if frappe.session.user == "Guest" or not (set(frappe.get_roles()) & {*TOPUP_ROLES, "System Manager"}):
		frappe.throw("The prepaid subscription credit is for the Finance Office and the President.", frappe.PermissionError)


def view() -> dict:
	"""What the page shows: the credit as estavo-hooks has it, straight from hooks (never the cached answer, which is for the licence state)."""
	from estate_ops.payments import hooks_client

	require_staff()
	try:
		out = hooks_client.call("GET", "/v1/wallet")
	except hooks_client.HooksError:
		return {"available": False}
	import datetime as dt

	entries = [{**e, "date": frappe.utils.formatdate(dt.datetime.fromtimestamp(e["at"]).date())} for e in out.get("entries") or []]
	return {"available": True, **{k: out.get(k) for k in ("balance", "plan", "expected_monthly_charge", "target_balance", "activated", "negative_since",
	                                                     "topup_request", "units", "environment", "transfer")}, "entries": entries,
	        "statements": issued_statements(), "receipts": issued_receipts(), "invoices": issued_invoices()}


@frappe.whitelist()
def document(period, doc="statement"):
	"""Download one issued statement or VAT invoice as a PDF (staff only)."""
	import re

	from estate_ops.payments import hooks_client

	require_staff()
	if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(period)) or doc not in ("statement", "invoice"):
		frappe.throw("No such document.")
	try:
		content = hooks_client.call_bytes(f"/v1/statements/{period}/{doc}")
	except hooks_client.HooksError:
		frappe.throw("That document is not available.")
	frappe.local.response.update({"filename": f"{doc}-{period}.pdf", "filecontent": content, "type": "pdf"})


@frappe.whitelist()
def receipt(number):
	"""Download one receipt for licence credit as a PDF (staff only)."""
	import re

	from estate_ops.payments import hooks_client

	require_staff()
	if not re.fullmatch(r"RCT-\d{4}-\d{6}", str(number)):
		frappe.throw("No such receipt.")
	try:
		content = hooks_client.call_bytes(f"/v1/receipts/{number}")
	except hooks_client.HooksError:
		frappe.throw("That receipt is not available.")
	frappe.local.response.update({"filename": f"{number}.pdf", "filecontent": content, "type": "pdf"})


@frappe.whitelist()
def invoice(number):
	"""Download one renewal or maintenance invoice as a PDF (staff only)."""
	import re

	from estate_ops.payments import hooks_client

	require_staff()
	if not re.fullmatch(r"FLX-\d{4}-\d{6}", str(number)):
		frappe.throw("No such invoice.")
	try:
		content = hooks_client.call_bytes(f"/v1/invoices/{number}")
	except hooks_client.HooksError:
		frappe.throw("That invoice is not available.")
	frappe.local.response.update({"filename": f"{number}.pdf", "filecontent": content, "type": "pdf"})


@frappe.whitelist(methods=["POST"])
def pay_invoice(number):
	"""Pay a renewal or maintenance invoice by card or bank transfer on Paystack's page (to Flexsource's own account, no split)."""
	import re

	from estate_ops.payments import hooks_client
	from estate_ops.payments.gateway import active_account

	require_staff()
	if not re.fullmatch(r"FLX-\d{4}-\d{6}", str(number)):
		frappe.throw("No such invoice.")
	company = frappe.db.get_single_value("Global Defaults", "default_company") or (frappe.get_all("Company", pluck="name", limit=1) or [None])[0]
	account = active_account(company) if company else None
	body = {"email": frappe.db.get_value("User", frappe.session.user, "email") or "billing@flexsourceltd.com",
	        "account_environment": getattr(account, "environment", None) or "sandbox", "callback_url": frappe.utils.get_url(PAGE)}
	try:
		out = hooks_client.call("POST", f"/v1/invoices/{number}/pay", body)
	except hooks_client.HooksError as e:
		frappe.throw(str(e))
	from estate_ops import master

	master.log_action("Invoice payment started", target=number, reason=f"{frappe.session.user} started a payment of invoice {number}", details=frappe.as_json({"total": out.get("total")}))
	return {"url": out["authorization_url"], "reference": out["reference"], "total": out["total"]}


@frappe.whitelist()
def invoice_payment_status(reference):
	"""The payer is back from Paystack: settle the invoice now if it was paid, and say so."""
	from estate_ops.payments import hooks_client

	require_staff()
	try:
		out = hooks_client.call("GET", "/v1/invoice-pay/verify/" + frappe.utils.escape_html(str(reference)))
	except hooks_client.HooksError as e:
		return {"status": "unknown", "paid": False, "note": str(e)[:160]}
	return {"status": out.get("status"), "paid": bool(out.get("paid"))}


@frappe.whitelist(methods=["POST"])
def quote(amount):
	"""The cost of a top-up before paying: the amount credited, Paystack's fee (if the client bears it) and the total."""
	from estate_ops.payments import hooks_client

	require_staff()
	try:
		return hooks_client.call("POST", "/v1/topup/quote", {"amount": amount})
	except hooks_client.HooksError as e:
		frappe.throw(str(e))


@frappe.whitelist(methods=["POST"])
def start(amount):
	"""Start the card checkout for a top-up; the answer carries the Paystack page to go to."""
	from estate_ops.payments import hooks_client
	from estate_ops.payments.gateway import active_account

	require_staff()
	company = frappe.db.get_single_value("Global Defaults", "default_company") or (frappe.get_all("Company", pluck="name", limit=1) or [None])[0]
	account = active_account(company) if company else None
	environment = getattr(account, "environment", None) or "sandbox"
	prefix = hooks_client.own_prefix(company)
	reference = f"{prefix}-TOPUP-{frappe.utils.now_datetime():%Y%m%d%H%M%S}-{frappe.generate_hash(length=5)}"
	body = {"reference": reference, "amount": amount, "email": frappe.db.get_value("User", frappe.session.user, "email") or "billing@flexsourceltd.com",
	        "account_environment": environment, "callback_url": frappe.utils.get_url(PAGE)}
	try:
		out = hooks_client.call("POST", "/v1/topup", body)
	except hooks_client.HooksError as e:
		frappe.throw(str(e))
	from estate_ops import master

	master.log_action("Top-up started", target=reference, reason=f"{frappe.session.user} started a top-up of {amount}", details=frappe.as_json({"total": out.get("total")}))
	return {"url": out["authorization_url"], "reference": reference, "credited": out["credited"], "fee": out["fee"], "total": out["total"]}


@frappe.whitelist()
def status(reference):
	"""The payer is back (or the page is polling): verify the top-up with estavo-hooks and say whether it has been credited."""
	from estate_ops.payments import hooks_client

	require_staff()
	try:
		out = hooks_client.call("GET", "/v1/topup/verify/" + frappe.utils.escape_html(str(reference)))
	except hooks_client.HooksError as e:
		return {"status": "unknown", "credited": False, "note": str(e)[:160]}
	if out.get("credited"):
		refresh()  # the licence state follows the new balance at once
	return {"status": out.get("status"), "credited": bool(out.get("credited"))}
