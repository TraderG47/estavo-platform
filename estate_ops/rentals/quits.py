"""Rent module R5a: quit notices (rent spec 10).

A Quit Notice is a record on the lease, given by the landlord (the estate) to the renter or by the renter to the landlord: Draft, Served, Acknowledged, Withdrawn, Completed (move-out,
R5b) or Holding over (the quit date passed with the renter still there).

* **The notice period** is the lease's own (`quit_notice_months`, from its agreement, which wins), else the estate's setting for the lease's rent frequency (monthly 1, quarterly 3,
  half-yearly 3, yearly 6: the Lagos Tenancy Law 2011 s.13(1), which does not apply everywhere; the lawyer confirms). The earliest valid quit date is the day served plus the period.
  An earlier date is WARNED about, never blocked, and the notice is marked short.
* A landlord's notice opens through the same confirmed-opening gate as the other notices (`notice_gate`); delivery by hand or post is recorded with a scan.
* While a notice runs the lease shows Notice served and **no rent period is made after the quit date** (`schedule.rebuild` reads `quit_date_of`); withdrawing it restores them.
* 30, 7 and 1 days before the quit date the renter and the office are reminded; if the date passes with the renter still there the notice becomes Holding over and the office and the owner are alerted.
* **Use and occupation**: while Holding over, staff may switch on a per-period charge (off by default; the last rent, or another amount with a reason), invoiced like rent but labelled use and occupation, stopping at move-out.
* **Arrears alert**: a monthly lease with 6 months' rent in arrears, or a quarterly or half-yearly lease with a year's, alerts the office and the owner once. ESTAVO changes nothing on the lease."""
import secrets

import frappe
from frappe import _
from frappe.utils import add_days, add_months, flt, fmt_money, formatdate, getdate, now_datetime, today

from estate_ops.rentals import invoicing, leases, messages, notice_gate, reviews, schedule
from estate_ops.rentals.leases import LEASE

QUIT = "Quit Notice"
DRAFT, SERVED, ACKNOWLEDGED, WITHDRAWN, COMPLETED, HOLDING = "Draft", "Served", "Acknowledged", "Withdrawn", "Completed", "Holding over"
RUNNING = (SERVED, ACKNOWLEDGED, HOLDING)  # the notice is in effect
OPEN = (DRAFT,) + RUNNING
DEFAULT_MONTHS = {"Monthly": 1, "Quarterly": 3, "Half-yearly": 3, "Yearly": 6}
SETTING = {"Monthly": "quit_notice_months_monthly", "Quarterly": "quit_notice_months_quarterly", "Half-yearly": "quit_notice_months_half_yearly", "Yearly": "quit_notice_months_yearly"}
REMINDERS = ((30, "reminded_30_on"), (7, "reminded_7_on"), (1, "reminded_1_on"))
ARREARS_MONTHS = {"Monthly": 6, "Quarterly": 12, "Half-yearly": 12}  # a year's rent for the longer frequencies
DEFAULT_TEXT = ("<p>Dear {renter},</p><p>This is notice that your tenancy of {unit} ends. You are required to give up possession on or before <b>{quit_date}</b>.</p>"
                "<p>Reason: {reason}</p><p>Served on {served_on}.</p><p>{estate}</p>")


def _staff():
	frappe.only_for(leases.STAFF + ("System Manager",))


def link(token: str) -> str:
	return f"{frappe.utils.get_url()}/quit-notice/{token}"


def by_token(token: str | None):
	rows = frappe.get_all(QUIT, filters={"token_hash": reviews._hash(token)}, pluck="name") if token else []
	if not rows:
		raise frappe.PermissionError
	return frappe.get_doc(QUIT, rows[0])


# -- the period and the date -----------------------------------------------------------------------------------------------------------------
def period(lease) -> tuple:
	"""(months, where it came from): the agreement's own, else the estate's setting for the frequency, else the legal default."""
	if lease.get("quit_notice_months"):
		return int(lease.quit_notice_months), "the lease's agreement"
	value = frappe.db.get_value("Estate Settings", lease.company, SETTING[lease.rent_frequency])
	if value not in (None, ""):
		return int(value), "the estate's setting for " + lease.rent_frequency.lower() + " rent"
	return DEFAULT_MONTHS[lease.rent_frequency], "the default for " + lease.rent_frequency.lower() + " rent"


def earliest(lease, served_on=None):
	months, _where = period(lease)
	return getdate(add_months(getdate(served_on or today()), months))


def quit_date_of(lease_name: str):
	"""The quit date of the notice that is in effect on a lease, or None: rent is not scheduled past it."""
	return frappe.db.get_value(QUIT, {"lease": lease_name, "status": ["in", RUNNING]}, "quit_date", order_by="creation desc")


# -- the actions -----------------------------------------------------------------------------------------------------------------------------
@frappe.whitelist(methods=["POST"])
def create(lease: str, reason: str, quit_date: str | None = None) -> dict:
	"""A Draft Notice to Quit from the estate. The date left out is the earliest the period allows; an earlier one is allowed with a warning."""
	_staff()
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give a reason."))
	doc = frappe.get_doc(LEASE, lease)
	if doc.status not in (leases.ACTIVE, leases.EXPIRING):
		frappe.throw(_("A notice to quit is for a lease that is running and has no notice on it yet."))
	if frappe.db.exists(QUIT, {"lease": lease, "status": ["in", OPEN]}):
		frappe.throw(_("This lease already has a quit notice that is not finished: withdraw it first."))
	soonest = earliest(doc)
	date = getdate(quit_date) if quit_date else soonest
	months, where = period(doc)
	warning = ""
	if date < soonest:
		warning = _("The notice period is {0} month(s) ({1}): served today, the earliest quit date is {2}. {3} is shorter than that. The notice will be marked short, and the renter may contest it.").format(
			months, where, formatdate(soonest), formatdate(date))
	notice = frappe.get_doc({"doctype": QUIT, "lease": lease, "company": doc.company, "unit": doc.unit, "given_by": "Landlord", "status": DRAFT, "quit_date": date, "earliest_date": soonest,
	                         "period_months": months, "period_source": where, "short_notice": 1 if date < soonest else 0, "reason": reason.strip(), "issued_by": frappe.session.user})
	notice.insert(ignore_permissions=True)
	return {"name": notice.name, "warning": warning}


def notice_html(notice, lease, kind: str = "quit") -> str:
	e = frappe.utils.escape_html
	unit = frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit
	estate = frappe.db.get_value("Estate Settings", lease.company, "estate_display_name") or lease.company
	renter = frappe.db.get_value("Customer", lease.billing_customer, "customer_name") or lease.billing_customer
	if kind == "intention":
		body = (f"<p>Dear {e(renter)},</p><p>We acknowledge your notice of intention to quit {e(unit)}, received on {formatdate(notice.served_on, 'd MMMM yyyy')}. "
		        f"Your tenancy will end on <b>{formatdate(notice.quit_date, 'd MMMM yyyy')}</b>. Please arrange the move-out with the estate office.</p><p>{e(estate)}</p>")
		title = "Acknowledgement of notice of intention to quit"
	else:
		values = {"renter": e(renter), "unit": e(unit), "quit_date": formatdate(notice.quit_date, "d MMMM yyyy"), "served_on": formatdate(notice.served_on, "d MMMM yyyy"), "reason": e(notice.reason or ""), "estate": e(estate)}

		class _Safe(dict):
			def __missing__(self, key):
				return "{" + key + "}"

		text = frappe.db.get_value("Estate Settings", lease.company, "quit_notice_text") or DEFAULT_TEXT
		body = text.format_map(_Safe(values))
		title = "Notice to quit"
	return f"<html><body style='font-family:sans-serif;font-size:13px'><h2>{e(estate)}</h2><h3>{title}</h3><p>Reference: {e(notice.name)}</p>{body}</body></html>"


def _save_pdf(notice, html: str) -> str:
	from frappe.utils.pdf import get_pdf

	f = frappe.get_doc({"doctype": "File", "file_name": f"{notice.name}-notice.pdf", "content": get_pdf(html), "is_private": 1, "attached_to_doctype": QUIT, "attached_to_name": notice.name,
	                    "attached_to_field": "notice_file"})
	f.insert(ignore_permissions=True)
	return f.file_url


def _put_lease_on_notice(lease_name: str):
	lease = frappe.get_doc(LEASE, lease_name)
	if lease.status in (leases.ACTIVE, leases.EXPIRING):
		leases._change_status(lease, leases.NOTICE)
		lease.flags.terms_change = True
		lease.save(ignore_permissions=True)
	schedule.rebuild(frappe.get_doc(LEASE, lease_name))


def _take_lease_off_notice(lease_name: str):
	lease = frappe.get_doc(LEASE, lease_name)
	if lease.status == leases.NOTICE and not frappe.db.exists(QUIT, {"lease": lease_name, "status": ["in", RUNNING]}):
		leases._change_status(lease, leases.ACTIVE)
		lease.flags.terms_change = True
		lease.save(ignore_permissions=True)
	schedule.rebuild(frappe.get_doc(LEASE, lease_name))


@frappe.whitelist(methods=["POST"])
def serve(name: str) -> dict:
	"""Serve a landlord's notice by e-mail: a PDF and a personal link (confirmed-opening gate). The notice period counts from today; a shorter date marks it short."""
	_staff()
	notice = frappe.get_doc(QUIT, name)
	if notice.status != DRAFT or notice.given_by != "Landlord":
		frappe.throw(_("Only a draft notice from the estate is served."))
	lease = frappe.get_doc(LEASE, notice.lease)
	if lease.status not in (leases.ACTIVE, leases.EXPIRING):
		frappe.throw(_("The lease is no longer running."))
	soonest = earliest(lease)
	short = getdate(notice.quit_date) < soonest
	token = secrets.token_urlsafe(32)
	notice.db_set({"status": SERVED, "served_on": today(), "served_how": "E-mail", "earliest_date": soonest, "short_notice": 1 if short else 0, "token_hash": reviews._hash(token), "issued_by": frappe.session.user})
	notice.reload()
	notice.db_set("notice_file", _save_pdf(notice, notice_html(notice, lease)))
	_tell_renter(notice, lease, token)
	_put_lease_on_notice(lease.name)
	reviews._log(lease.name, "Quit notice", "", f"{notice.name}: quit by {notice.quit_date}", notice.reason)
	return {"name": name, "short": bool(short), "earliest": str(soonest)}


def _tell_renter(notice, lease, token):
	try:
		email = reviews.renter_email(notice)
		if not email:
			return
		pdf = frappe.get_doc("File", {"attached_to_doctype": QUIT, "attached_to_name": notice.name, "attached_to_field": "notice_file"})
		unit = frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit
		messages.send(lease.company, recipients=[email], subject=_("Notice to quit {0}").format(unit), attachments=[{"fname": pdf.file_name, "fcontent": pdf.get_content()}],
			message=_("<p>A notice to quit {0}, with the date you must leave ({1}), is attached. You can see it and confirm you have received it here: <a href='{2}'>{2}</a></p>").format(
				frappe.utils.escape_html(unit), formatdate(notice.quit_date, "d MMM yyyy"), link(token)))
	except Exception:
		frappe.log_error(title="Quit notice e-mail was not sent", message=notice.name)


@frappe.whitelist(methods=["POST"])
def record_renter_notice(lease: str, quit_date: str, received_on: str, reason: str = "", how: str = "Received from the renter") -> dict:
	"""The renter gave notice (to staff, in writing or in person): a Notice of Intention to Quit is recorded and acknowledged to them. It is warned about, not blocked, when shorter than the period."""
	_staff()
	doc = frappe.get_doc(LEASE, lease)
	if doc.status not in (leases.ACTIVE, leases.EXPIRING):
		frappe.throw(_("A notice to quit is for a lease that is running and has no notice on it yet."))
	if frappe.db.exists(QUIT, {"lease": lease, "status": ["in", OPEN]}):
		frappe.throw(_("This lease already has a quit notice that is not finished: withdraw it first."))
	if getdate(received_on) > getdate(today()):
		frappe.throw(_("The date received cannot be in the future."))
	if getdate(quit_date) < getdate(received_on):
		frappe.throw(_("The quit date cannot be before the notice was received."))
	soonest = earliest(doc, received_on)
	months, where = period(doc)
	short = getdate(quit_date) < soonest
	notice = frappe.get_doc({"doctype": QUIT, "lease": lease, "company": doc.company, "unit": doc.unit, "given_by": "Renter", "status": SERVED, "quit_date": getdate(quit_date), "earliest_date": soonest,
	                         "period_months": months, "period_source": where, "short_notice": 1 if short else 0, "reason": (reason or "").strip(), "served_on": getdate(received_on), "served_how": how,
	                         "issued_by": frappe.session.user})
	notice.insert(ignore_permissions=True)
	notice.db_set("notice_file", _save_pdf(notice, notice_html(notice, doc, "intention")))
	try:
		email = reviews.renter_email(notice)
		if email:
			pdf = frappe.get_doc("File", {"attached_to_doctype": QUIT, "attached_to_name": notice.name, "attached_to_field": "notice_file"})
			frappe.sendmail(recipients=[email], subject=_("We have your notice of intention to quit"), attachments=[{"fname": pdf.file_name, "fcontent": pdf.get_content()}],
				message=_("<p>We acknowledge your notice of intention to quit. Your tenancy ends on {0}. The acknowledgement is attached.</p>").format(formatdate(quit_date, "d MMM yyyy")))
	except Exception:
		frappe.log_error(title="Acknowledgement of a renter's notice was not sent", message=notice.name)
	_put_lease_on_notice(lease)
	reviews._log(lease, "Quit notice", "", f"{notice.name}: the renter gives notice, leaving {quit_date}", reason)
	warning = _("The notice is shorter than the {0} month(s) period ({1}): the earliest date was {2}.").format(months, where, formatdate(soonest)) if short else ""
	return {"name": notice.name, "warning": warning}


@frappe.whitelist(methods=["POST"])
def record_service(name: str, how: str, served_on: str, scan: str) -> str:
	"""Staff record that the notice was served by hand or by post, with a scan of the signed copy (evidence of delivery)."""
	_staff()
	if how not in ("By hand", "By post"):
		frappe.throw(_("Say whether it was served by hand or by post."))
	if not (scan or "").strip():
		frappe.throw(_("Attach the scan of the served copy: without it service is not recorded."))
	if getdate(served_on) > getdate(today()):
		frappe.throw(_("The service date cannot be in the future."))
	notice = frappe.get_doc(QUIT, name)
	if notice.status not in (SERVED, ACKNOWLEDGED) or notice.given_by != "Landlord":
		frappe.throw(_("Only a notice from the estate that has been served takes a record of service."))
	notice.db_set({"served_how": how, "served_on": getdate(served_on), "service_scan": scan})
	reviews._log(notice.lease, "Quit notice", notice.name, f"Served {how.lower()} on {served_on}", notice.reason)
	return notice.name


def page_state(token: str) -> dict:
	try:
		notice = by_token(token)
	except frappe.PermissionError:
		return {"ok": False}
	lease = frappe.get_doc(LEASE, notice.lease)
	unit = frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit
	if not notice_gate.has_proof(notice):
		return {"ok": True, "stage": "code" if notice_gate.code_asked(notice) else "gate", "unit": unit, "email": notice_gate.masked(reviews.renter_email(notice))}
	return {"ok": True, "stage": "notice", "status": notice.status, "unit": unit, "quit_date": formatdate(notice.quit_date, "d MMMM yyyy"), "served_on": formatdate(notice.served_on, "d MMMM yyyy"),
	        "reason": notice.reason, "open": notice.status == SERVED, "answer": "Received" if notice.acknowledged_on else ""}


def confirm_opening(token: str, via: str) -> bool:
	notice = by_token(token)
	return False if notice.status in (WITHDRAWN, COMPLETED, DRAFT) else notice_gate.confirm_opening(notice, via)


def acknowledge(token: str, note: str = "", via: str = "Portal") -> str:
	"""The renter confirms they have received the notice (it does not agree with it, and the notice does not need it)."""
	notice = by_token(token)
	if notice.status != SERVED:
		frappe.throw(_("This notice has already been confirmed or is no longer open."))
	notice.db_set({"status": ACKNOWLEDGED, "acknowledged_on": now_datetime(), "acknowledged_via": via, "acknowledged_note": (note or "").strip()})
	return ACKNOWLEDGED


@frappe.whitelist(methods=["POST"])
def record_acknowledgement(name: str, note: str) -> str:
	"""Staff record that the renter confirmed receipt (in person, in writing)."""
	_staff()
	notice = frappe.get_doc(QUIT, name)
	if notice.status != SERVED:
		frappe.throw(_("Only a served notice takes a recorded acknowledgement."))
	if len((note or "").strip()) < 3:
		frappe.throw(_("Say how the renter acknowledged it (who, when, how)."))
	notice.db_set({"status": ACKNOWLEDGED, "acknowledged_on": now_datetime(), "acknowledged_via": "Recorded by staff", "acknowledged_note": note.strip()})
	return ACKNOWLEDGED


@frappe.whitelist(methods=["POST"])
def withdraw(name: str, reason: str) -> str:
	"""Withdraw a notice (the renter stays): the lease goes back to running and the rent periods past the quit date come back."""
	_staff()
	notice = frappe.get_doc(QUIT, name)
	if notice.status not in OPEN:
		frappe.throw(_("Only a notice that is not finished is withdrawn."))
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give a reason."))
	notice.db_set({"status": WITHDRAWN, "decided_by": frappe.session.user, "decision_note": reason.strip()})
	_take_lease_off_notice(notice.lease)
	reviews._log(notice.lease, "Quit notice", notice.name, "Withdrawn", reason)
	return WITHDRAWN


# -- the daily job ---------------------------------------------------------------------------------------------------------------------------
def _remind(notice, lease, days: int):
	unit = frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit
	try:
		email = reviews.renter_email(notice)
		if email:
			messages.send(lease.company, recipients=[email], subject=_("Reminder: you are to leave {0} in {1} day(s)").format(unit, days),
				message=_("<p>This is a reminder that the notice to quit {0} ends on {1}. Please arrange your move-out with the estate office.</p>").format(frappe.utils.escape_html(unit), formatdate(notice.quit_date, "d MMM yyyy")))
	except Exception:
		frappe.log_error(title="Quit notice reminder was not sent", message=notice.name)
	reviews._alert(notice, lease, _("{unit} is to be vacated soon"), _("The quit date for {unit} is in %s day(s) (notice {name}).") % days)


def daily(company: str | None = None) -> dict:
	out = {"reminded": 0, "holding": 0, "unopened": 0, "arrears": 0}
	day = getdate(today())
	for name in frappe.get_all(QUIT, filters={"status": ["in", RUNNING], **({"company": company} if company else {})}, pluck="name"):
		notice = frappe.get_doc(QUIT, name)
		lease = frappe.get_doc(LEASE, notice.lease)
		quit_day = getdate(notice.quit_date)
		left = (quit_day - day).days
		due = [(d, f) for d, f in REMINDERS if 0 <= left <= d]
		if notice.status != HOLDING and due and not messages.held(lease.company):
			d, f = min(due)  # the nearest threshold that applies: a notice served 5 days before the date is reminded once now (the 7-day one), then at 1 day, never daily
			if not notice.get(f):
				for bigger, field in REMINDERS:
					if bigger >= d and not notice.get(field):
						notice.db_set(field, today())
				_remind(notice, lease, left)
				out["reminded"] += 1
		if quit_day < day and notice.status in (SERVED, ACKNOWLEDGED):
			notice.db_set("status", HOLDING)
			notice.reload()
		if notice.status == HOLDING and notice.uo_enabled:
			out["use_and_occupation"] = out.get("use_and_occupation", 0) + raise_use_and_occupation(notice)
		if notice.status == HOLDING and not notice.holding_alert_on and not messages.held(lease.company):
			notice.db_set("holding_alert_on", today())
			reviews._alert(notice, lease, _("{unit}: the renter is holding over"), _("The quit date {until} has passed and the renter of {unit} has not moved out (notice {name}). Any further legal step is recorded as a document on the lease.").replace("{until}", str(notice.quit_date)))
			out["holding"] += 1
		if notice.given_by == "Landlord" and notice.status == SERVED and not notice.opened_on and not notice.unopened_alert_on and notice.served_how == "E-mail" and not messages.held(lease.company):
			days_set = frappe.db.get_value("Estate Settings", lease.company, "notice_unopened_alert_days")
			if getdate(add_days(notice.served_on, 3 if days_set in (None, "") else int(days_set))) <= day:
				notice.db_set("unopened_alert_on", today())
				reviews._alert(notice, lease, _("A notice to quit {unit} has not been opened"), _("The renter of {unit} has not opened notice {name}. A fresh link has been sent; consider serving it by hand."))
				token = secrets.token_urlsafe(32)
				notice.db_set("token_hash", reviews._hash(token))
				_tell_renter(notice, lease, token)
				out["unopened"] += 1
	out["arrears"] = arrears_alerts(company)
	return out


# -- use and occupation (holding over) -----------------------------------------------------------------------------------------------------------
UO_ITEM = "Use and occupation"


def last_rent(notice) -> float:
	"""The rent of the last period before the quit date: the default use-and-occupation amount."""
	lease = frappe.get_doc(LEASE, notice.lease)
	return flt(reviews.rent_for(lease, notice.quit_date))


@frappe.whitelist(methods=["POST"])
def set_use_and_occupation(name: str, on: int, amount: float | None = None, reason: str = "") -> dict:
	"""While a notice is Holding over, staff may switch on a per-period charge for use and occupation (off by default). The amount is the last rent; another amount needs a reason.
	It is invoiced like rent, labelled use and occupation (not rent), credited to Rent Payable to Owners, and stops at move-out. Invoices already raised stay."""
	_staff()
	notice = frappe.get_doc(QUIT, name)
	if not int(on or 0):
		notice.db_set({"uo_enabled": 0})
		reviews._log(notice.lease, "Use and occupation", notice.name, "Switched off", reason or "-")
		return {"enabled": False}
	if notice.status != HOLDING:
		frappe.throw(_("Use and occupation can be charged only while the renter is holding over, past the quit date."))
	default = last_rent(notice)
	value = round(flt(amount), 2) if amount else default
	if value <= 0:
		frappe.throw(_("The amount must be above zero."))
	if abs(value - default) > 0.005 and len((reason or "").strip()) < 3:
		frappe.throw(_("The last rent was {0}: give a reason for charging another amount.").format(fmt_money(default, currency="NGN")))
	notice.db_set({"uo_enabled": 1, "uo_amount": value, "uo_reason": (reason or "").strip() if abs(value - default) > 0.005 else "", "uo_by": frappe.session.user, "uo_on": today()})
	reviews._log(notice.lease, "Use and occupation", notice.name, f"Switched on at {value} per rent period", reason or "the last rent")
	return {"enabled": True, "amount": value, "default": default}


def raise_use_and_occupation(notice) -> int:
	"""One invoice for each rent period that begins after the quit date (the periods stay anchored to the lease start), once its invoice date has come. Booked like rent."""
	from estate_ops.billing import monthly

	lease = frappe.get_doc(LEASE, notice.lease)
	invoicing.ensure_rent_item(lease.company, UO_ITEM)
	unit = frappe.get_doc("Unit", lease.unit)
	made, day = 0, getdate(today())
	for _seq, begin, finish in schedule.periods(lease.start_date, add_days(day, leases.lead_days(lease)), lease.rent_frequency):
		if getdate(begin) <= getdate(notice.quit_date) or getdate(add_days(begin, -leases.lead_days(lease))) > day:
			continue
		if frappe.db.exists("Sales Invoice", {"uo_notice": notice.name, "uo_period": begin, "docstatus": ["!=", 2]}):
			continue
		label = _("Use and occupation (not rent) for {0} to {1}").format(formatdate(begin, "d MMM yyyy"), formatdate(finish, "d MMM yyyy"))
		invoice = monthly.make_invoice(lease.company, unit, lease.billing_customer, invoicing.KIND, [{"item": UO_ITEM, "amount": notice.uo_amount, "description": f"{label} ({unit.name})"}],
		                               begin, max(getdate(begin), day), label=label, posting_date=day)
		frappe.db.set_value("Sales Invoice", invoice.name, {"use_and_occupation": 1, "uo_notice": notice.name, "uo_period": begin})
		made += 1
		try:
			email = reviews.renter_email(notice)
			if email:
				messages.send(lease.company, recipients=[email], subject=_("Use and occupation charge for {0}").format(unit.unit_name or unit.name),
					message=_("<p>You are still in occupation after the date you were to leave. A charge of {0} for use and occupation (this is not rent) has been raised for {1} to {2}: invoice {3}.</p>").format(
						fmt_money(notice.uo_amount, currency="NGN"), formatdate(begin, "d MMM yyyy"), formatdate(finish, "d MMM yyyy"), invoice.name))
		except Exception:
			frappe.log_error(title="Use and occupation e-mail was not sent", message=invoice.name)
	return made


def arrears_months(lease) -> float:
	"""Rent in arrears, in months of rent: the unpaid balance of the rent invoices already due, over the monthly equivalent of the rent."""
	owed = 0.0
	for row in schedule.rows_of(lease.name):
		if row.invoice and row.status in (schedule.INVOICED, schedule.PART, schedule.OVERDUE) and getdate(row.due_date) < getdate(today()):
			owed += flt(frappe.db.get_value("Sales Invoice", row.invoice, "outstanding_amount"))
	monthly = flt(reviews.current_rent(lease)) / schedule.months_in(lease.rent_frequency)
	return owed / monthly if monthly else 0.0


def arrears_alerts(company: str | None = None) -> int:
	"""A monthly lease 6 months in arrears, a quarterly or half-yearly lease a year: the office and the owner are alerted once. Nothing on the lease changes."""
	count = 0
	for name in frappe.get_all(LEASE, filters={"status": ["in", leases.LIVE], "arrears_alert_on": ["is", "not set"], **({"company": company} if company else {})}, pluck="name"):
		lease = frappe.get_doc(LEASE, name)
		limit = ARREARS_MONTHS.get(lease.rent_frequency)
		if limit and not messages.held(lease.company) and arrears_months(lease) >= limit:
			frappe.db.set_value(LEASE, name, "arrears_alert_on", today(), update_modified=False)
			reviews._alert(lease, lease, _("{unit}: rent arrears of {0} months").replace("{0}", str(limit)),
			               _("The renter of {unit} is {0} months' rent in arrears ({name}): the tenancy may have lapsed under s.13; take legal advice. ESTAVO has changed nothing on the lease.").replace("{0}", str(limit)))
			count += 1
	return count
