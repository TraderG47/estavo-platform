"""Rent module R4a: rent reviews (rent spec 9). A rent change is never an edit to the lease: it is a Rent Review record.

Draft -> Notice served -> Accepted or Objected -> Effective, or Withdrawn at any point before it is in force.

* The new rent starts on the first day of a rent period (a boundary of the lease's own schedule), no sooner than the notice period after the notice is served, and
  never on a period that is already invoiced. The system suggests the first date that fits.
* **A review is binding once it is Accepted** (the renter agreed, or staff confirmed an objection, or the renter said nothing by the time the first affected rent is invoiced).
  Binding reviews decide the rent of every period that starts on or after their date: `rent_for`. `schedule.rebuild` calls it, so unbilled rows follow and invoiced rows never change.
  The lease's own `rent_amount` stays the rent the lease began with; the rent history lists what applied when.
* An objection stops the review until staff confirm it, or withdraw it (a revised proposal is a new review).
* One review is open on a lease at a time."""
import secrets

import frappe
from frappe import _
from frappe.utils import add_days, add_months, flt, fmt_money, formatdate, getdate, now_datetime, today

from estate_ops.rentals import leases, messages, notice_gate, schedule
from estate_ops.rentals.leases import CHANGE_LOG, LEASE, LIVE

REVIEW = "Rent Review"
DRAFT, SERVED, ACCEPTED, OBJECTED, EFFECTIVE, WITHDRAWN = "Draft", "Notice served", "Accepted", "Objected", "Effective", "Withdrawn"
OPEN = (DRAFT, SERVED, ACCEPTED, OBJECTED)
BINDING = (ACCEPTED, EFFECTIVE)
STAFF = leases.STAFF
DEFAULT_TEXT = ("<p>Dear {renter},</p><p>This is notice that the rent for {unit} will change. The rent is now {old_rent}. From {effective_date} it will be {new_rent}.</p>"
                "<p>Reason: {reason}</p><p>If you agree, choose Accept on the page we e-mailed to you. If you do not, choose Object and tell us why; the estate office will contact you before the change takes effect. "
                "If we do not hear from you, the change takes effect on {effective_date} once this notice has reached you.</p><p>{estate}</p>")


def _staff():
	frappe.only_for(STAFF + ("System Manager",))


def _hash(token: str) -> str:
	import hashlib

	return hashlib.sha256((token or "-").encode()).hexdigest()


def link(token: str) -> str:
	return f"{frappe.utils.get_url()}/rent-review/{token}"


# -- the rent in force -------------------------------------------------------------------------------------------------------------------
def binding(lease_name: str) -> list:
	return frappe.get_all(REVIEW, filters={"lease": lease_name, "status": ["in", BINDING]}, fields=["name", "effective_date", "new_rent", "status"], order_by="effective_date asc, creation asc")


def rent_for(lease, period_start) -> float:
	"""The rent of the period that starts on `period_start`: the lease's own rent, then each binding review whose date has come."""
	rent = flt(lease.rent_amount)
	for r in binding(lease.name):
		if getdate(r.effective_date) <= getdate(period_start):
			rent = flt(r.new_rent)
	return rent


def current_rent(lease, on=None) -> float:
	return rent_for(lease, on or today())


def history(lease_name: str) -> list:
	"""[{from, rent, review, status, notice_file}]: the lease's rent over time, newest last."""
	lease = frappe.get_doc(LEASE, lease_name)
	out = [{"from": str(lease.start_date), "rent": flt(lease.rent_amount), "review": None, "status": "Lease", "notice_file": None}]
	for r in frappe.get_all(REVIEW, filters={"lease": lease_name, "status": ["!=", WITHDRAWN]}, fields=["name", "effective_date", "new_rent", "status", "notice_file"], order_by="effective_date asc, creation asc"):
		out.append({"from": str(r.effective_date), "rent": flt(r.new_rent), "review": r.name, "status": r.status, "notice_file": r.notice_file})
	return out


@frappe.whitelist()
def rent_history(lease: str) -> list:
	_staff()
	return history(lease)


# -- the dates -----------------------------------------------------------------------------------------------------------------------------
def notice_months(lease) -> int:
	field = "rent_review_notice_months_monthly" if lease.rent_frequency == "Monthly" else "rent_review_notice_months_longer"
	value = frappe.db.get_value("Estate Settings", lease.company, field)
	return int(value) if value not in (None, "") else (1 if lease.rent_frequency == "Monthly" else 3)


def boundaries(lease) -> list:
	"""The dates a new rent could start: the first day of every rent period after the first that is not yet invoiced."""
	return [getdate(r.period_start) for r in schedule.rows_of(lease.name) if r.sequence > 1 and not r.invoice and r.status == schedule.SCHEDULED]


def suggest_date(lease, notice_date=None):
	"""The first period start that is not sooner than the notice period after `notice_date` (today by default); None when the lease has no such period left."""
	earliest = getdate(add_months(getdate(notice_date or today()), notice_months(lease)))
	return next((b for b in boundaries(lease) if b >= earliest), None)


def check_dates(lease, effective, notice_date=None, exclude=None):
	if lease.status not in LIVE:
		frappe.throw(_("A rent review is for a lease that is running."))
	effective = getdate(effective)
	if effective not in boundaries(lease):
		frappe.throw(_("The new rent must start on the first day of a rent period that has not been invoiced yet. The next one that fits is {0}.").format(
			formatdate(suggest_date(lease, notice_date)) if suggest_date(lease, notice_date) else _("none: the lease has no such period left")))
	if notice_date is not None:
		earliest = getdate(add_months(getdate(notice_date), notice_months(lease)))
		if effective < earliest:
			frappe.throw(_("The renter must have {0} month(s) notice: the new rent can start on {1} at the earliest. The first period start that fits is {2}.").format(
				notice_months(lease), formatdate(earliest), formatdate(suggest_date(lease, notice_date)) if suggest_date(lease, notice_date) else _("none")))
	other = frappe.db.exists(REVIEW, {"lease": lease.name, "status": ["in", OPEN], "name": ["!=", exclude or ""]})
	if other:
		frappe.throw(_("{0} is still open on this lease: withdraw it first, or wait until it is in force.").format(other))


# -- the actions -----------------------------------------------------------------------------------------------------------------------------
@frappe.whitelist(methods=["POST"])
def create(lease: str, reason: str, new_rent: float | None = None, percent: float | None = None, effective_date: str | None = None) -> str:
	"""A Draft rent review. Give the new rent or a percentage; leave the date out for the first one that fits."""
	_staff()
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give a reason."))
	doc = frappe.get_doc(LEASE, lease)
	effective = getdate(effective_date) if effective_date else suggest_date(doc)
	if not effective:
		frappe.throw(_("This lease has no rent period left that a new rent could start on."))
	check_dates(doc, effective)
	now = rent_for(doc, effective)
	if not new_rent and percent is None:
		frappe.throw(_("Give the new rent, or the percentage."))
	new = round(flt(new_rent), 2) if new_rent else round(now * (1 + flt(percent) / 100), 2)
	if new <= 0 or abs(new - now) < 0.005:
		frappe.throw(_("The new rent must be above zero and different from the rent now ({0}).").format(fmt_money(now, currency="NGN")))
	review = frappe.get_doc({"doctype": REVIEW, "lease": lease, "company": doc.company, "unit": doc.unit, "status": DRAFT, "current_rent": now, "new_rent": new,
	                         "percent_change": round((new - now) / now * 100, 2), "effective_date": effective, "reason": reason.strip(), "issued_by": frappe.session.user})
	review.insert(ignore_permissions=True)
	return review.name


def _settings_text(company: str) -> str:
	return frappe.db.get_value("Estate Settings", company, "rent_review_notice_text") or DEFAULT_TEXT


def notice_html(review, lease) -> str:
	e = frappe.utils.escape_html
	unit = frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit
	estate = frappe.db.get_value("Estate Settings", lease.company, "estate_display_name") or lease.company
	money = lambda v: fmt_money(v, currency="NGN")  # noqa: E731
	values = {"renter": e(frappe.db.get_value("Customer", lease.billing_customer, "customer_name") or lease.billing_customer), "unit": e(unit), "old_rent": money(review.current_rent),
	          "new_rent": money(review.new_rent), "effective_date": formatdate(review.effective_date, "d MMMM yyyy"), "reason": e(review.reason or ""), "estate": e(estate)}

	class _Safe(dict):
		def __missing__(self, key):
			return "{" + key + "}"

	body = _settings_text(lease.company).format_map(_Safe(values))
	return (f"<html><body style='font-family:sans-serif;font-size:13px'><h2>{e(estate)}</h2><h3>Rent review notice</h3><p>Date: {formatdate(today(), 'd MMMM yyyy')}<br>"
	        f"Reference: {e(review.name)}</p>{body}</body></html>")


def _save_pdf(review, html: str) -> str:
	from frappe.utils.pdf import get_pdf

	f = frappe.get_doc({"doctype": "File", "file_name": f"{review.name}-rent-review-notice.pdf", "content": get_pdf(html), "is_private": 1,
	                    "attached_to_doctype": REVIEW, "attached_to_name": review.name, "attached_to_field": "notice_file"})
	f.insert(ignore_permissions=True)
	return f.file_url


@frappe.whitelist(methods=["POST"])
def serve(name: str) -> str:
	"""Serve the notice: today is the notice date, so the dates are checked against the notice period now. The renter gets the PDF and a personal link."""
	_staff()
	review = frappe.get_doc(REVIEW, name)
	if review.status != DRAFT:
		frappe.throw(_("Only a draft review is served."))
	lease = frappe.get_doc(LEASE, review.lease)
	check_dates(lease, review.effective_date, notice_date=today(), exclude=name)
	token = secrets.token_urlsafe(32)
	review.db_set({"status": SERVED, "notice_date": today(), "token_hash": _hash(token), "issued_by": frappe.session.user})
	review.reload()
	review.db_set("notice_file", _save_pdf(review, notice_html(review, lease)))
	_tell_renter(review, lease, token)
	_log(lease.name, "Rent review", "", f"{review.name}: notice served, {fmt_money(review.new_rent, currency='NGN')} from {review.effective_date}", review.reason)
	return review.name


def _log(lease_name, field, old, new, reason):
	frappe.get_doc({"doctype": CHANGE_LOG, "lease": lease_name, "field": field, "old_value": str(old), "new_value": str(new), "reason": (reason or "-")[:140],
	                "changed_by": frappe.session.user, "changed_on": now_datetime()}).insert(ignore_permissions=True)


def _tell_renter(review, lease, token):
	"""E-mail the notice with its link. A failure never undoes the service of the notice: staff see it in the error log and can hand the PDF over."""
	try:
		email = frappe.db.get_value("Customer", lease.billing_customer, "email_id")
		if not email:
			return
		pdf = frappe.get_doc("File", {"attached_to_doctype": REVIEW, "attached_to_name": review.name, "attached_to_field": "notice_file"})
		unit = frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit
		messages.send(lease.company, recipients=[email], subject=_("Notice of a change in the rent for {0}").format(unit), attachments=[{"fname": pdf.file_name, "fcontent": pdf.get_content()}],
			message=_("<p>Your rent for {0} will change from {1} to {2}, starting {3}. The notice is attached. You can accept or object here: <a href='{4}'>{4}</a></p>").format(
				frappe.utils.escape_html(unit), fmt_money(review.current_rent, currency="NGN"), fmt_money(review.new_rent, currency="NGN"), formatdate(review.effective_date, "d MMM yyyy"), link(token)))
	except Exception:
		frappe.log_error(title="Rent review notice e-mail was not sent", message=review.name)


def by_token(token: str | None):
	rows = frappe.get_all(REVIEW, filters={"token_hash": _hash(token)}, pluck="name") if token else []
	if not rows:
		raise frappe.PermissionError
	return frappe.get_doc(REVIEW, rows[0])


def page_state(token: str) -> dict:
	"""What the guest page shows. A wrong link: a plain refusal. A link with no confirmation yet (a scanner, or the renter before the click): only that a notice is waiting, no figures.
	After the renter confirmed (code, or signed in as the renter) in this browser: the notice and the answer buttons."""
	try:
		review = by_token(token)
	except frappe.PermissionError:
		return {"ok": False}
	lease = frappe.get_doc(LEASE, review.lease)
	unit = frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit
	if not notice_gate.has_proof(review):
		return {"ok": True, "stage": "code" if notice_gate.code_asked(review) else "gate", "unit": unit, "email": notice_gate.masked(renter_email(review))}
	return {"ok": True, "stage": "notice", "status": review.status, "unit": unit, "old_rent": fmt_money(review.current_rent, currency="NGN"), "new_rent": fmt_money(review.new_rent, currency="NGN"),
	        "effective": formatdate(review.effective_date, "d MMMM yyyy"), "reason": review.reason, "open": review.status == SERVED, "answer": review.response}


def respond(token: str, answer: str, note: str = "", via: str = "Portal") -> str:
	"""The renter's answer through their personal link (or, later, WhatsApp). Accepting makes the review binding; objecting alerts staff and the owner."""
	review = by_token(token)
	if review.status != SERVED:
		frappe.throw(_("This notice has already been answered or is no longer open."))
	lease = frappe.get_doc(LEASE, review.lease)
	if answer not in ("accept", "object"):
		frappe.throw(_("Choose Accept or Object."))
	if answer == "object" and len((note or "").strip()) < 3:
		frappe.throw(_("Tell us why you object."))
	accepted = answer == "accept"
	review.db_set({"status": ACCEPTED if accepted else OBJECTED, "response": "Accepted" if accepted else "Objected", "responded_on": now_datetime(), "response_via": via,
	               "response_note": (note or "").strip()})
	if accepted:
		schedule.rebuild(lease)
	else:
		_alert_objection(review, lease)
	return review.status


def _alert(review, lease, subject, body, extra=""):
	"""E-mail the office staff and the building's owner. A failure to send is logged and never stops the job."""
	try:
		to = [r for r in frappe.get_all("Has Role", filters={"role": ["in", STAFF], "parenttype": "User"}, pluck="parent") if r not in ("Administrator", "Guest")]
		emails = {frappe.db.get_value("User", u, "email") for u in set(to) if frappe.db.get_value("User", u, "enabled")}
		owner = frappe.db.get_value("Building", frappe.db.get_value("Unit", lease.unit, "building"), "owner_customer")
		if owner:
			emails.add(frappe.db.get_value("Customer", owner, "email_id"))
		emails.discard(None)
		unit = frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit
		if emails:
			messages.send(lease.company, recipients=sorted(emails), subject=subject.format(unit=unit), message="<p>" + frappe.utils.escape_html(body.format(unit=unit, name=review.name) + extra) + "</p>")
	except Exception:
		frappe.log_error(title="Rent review alert was not sent", message=review.name)


def _alert_objection(review, lease):
	_alert(review, lease, _("The renter objects to a rent change at {unit}"), _("The renter of {unit} objects to review {name}: "),
	       extra=(review.response_note or "") + _(" The new rent does not start until the estate office confirms or withdraws the review."))


# -- evidence of delivery (spec 9, Gabriel 30 Dec) ------------------------------------------------------------------------------------
def silence_accepts(company: str) -> bool:
	value = frappe.db.get_value("Estate Settings", company, "rent_review_silence_accepts")
	return True if value is None else bool(int(value))


def evidence_date(review):
	"""The first day delivery is shown: the renter opened the notice through their link, or staff recorded service by hand or post (with the scan). None: not shown."""
	days = [getdate(d) for d in (review.opened_on, review.served_on) if d]
	return min(days) if days else None


def _threshold(review, lease):
	"""The day the first affected rent is due to be invoiced (the day before, for safety): after it a rent has gone out, so a notice must already be binding or it cannot be."""
	return getdate(add_days(review.effective_date, -(leases.lead_days(lease) + 1)))


def _move_for_late_delivery(review, lease):
	"""Delivery was shown only after the first affected rent was due to be invoiced: that rent went out at the old figure, and the new rent starts at the first period that is both
	after the evidence and the notice period away from it."""
	shown = evidence_date(review)
	if not shown or review.status not in (SERVED,) or getdate(shown) <= _threshold(review, lease):
		return
	new = suggest_date(lease, shown)
	if not new:
		review.db_set({"status": WITHDRAWN, "decision_note": "Delivery was shown too late: no rent period is left for a new rent", "decided_by": frappe.session.user})
		return
	if getdate(new) != getdate(review.effective_date):
		review.db_set({"effective_date": new, "moved_note": f"Delivered {shown}: the new rent starts {new}, the first period after delivery and the notice period"})


def confirm_opening(token: str, via: str) -> bool:
	"""The renter confirmed it is them (signed in, or the code): that is the evidence of opening. A bare visit to the link never reaches here (notice_gate)."""
	review = by_token(token)
	if review.status in (WITHDRAWN, EFFECTIVE):
		return False
	first = notice_gate.confirm_opening(review, via)
	if first:
		_move_for_late_delivery(review, frappe.get_doc(LEASE, review.lease))
	return first


def deliver_code(review, code: str):
	"""The seam for the phone channel: today the code goes to the e-mail on record for the billing renter."""
	lease = frappe.get_doc(LEASE, review.lease)
	email = frappe.db.get_value("Customer", lease.billing_customer, "email_id")
	if not email:
		frappe.throw(_("There is no e-mail address on record for this notice: ask the estate office to serve it by hand."))
	frappe.sendmail(recipients=[email], subject=_("Your code to view the rent notice"),
	                message=_("<p>Your code is <b>{0}</b>. It works for {1} minutes. If you did not ask for it, ignore this message.</p>").format(code, notice_gate.CODE_MINUTES))


def renter_email(review) -> str:
	lease = frappe.get_doc(LEASE, review.lease)
	return frappe.db.get_value("Customer", lease.billing_customer, "email_id") or ""


def signed_in_as_renter(review) -> bool:
	"""The person is signed in to the portal as one of this lease's renters."""
	user = frappe.session.user
	if user in (None, "Guest"):
		return False
	from estate_ops.portal import landlord

	lease = frappe.get_doc(LEASE, review.lease)
	renters = {r.customer for r in lease.renters}
	for contact in landlord.contacts_of_user(user):
		linked = set(frappe.get_all("Dynamic Link", filters={"parenttype": "Contact", "parent": contact, "link_doctype": "Customer"}, pluck="link_name"))
		if linked & renters:
			return True
	return False


@frappe.whitelist(methods=["POST"])
def record_service(name: str, how: str, served_on: str, scan: str) -> str:
	"""Staff record that the notice was served by hand or by post, with a scan of the signed copy: that is evidence of delivery."""
	_staff()
	if how not in ("By hand", "By post"):
		frappe.throw(_("Say whether it was served by hand or by post."))
	if not (scan or "").strip():
		frappe.throw(_("Attach the scan of the served copy: without it service is not recorded."))
	if getdate(served_on) > getdate(today()):
		frappe.throw(_("The service date cannot be in the future."))
	review = frappe.get_doc(REVIEW, name)
	if review.status != SERVED:
		frappe.throw(_("Only a notice that has been served and not yet answered takes a record of service."))
	review.db_set({"served_how": how, "served_on": getdate(served_on), "service_scan": scan})
	review.reload()
	_move_for_late_delivery(review, frappe.get_doc(LEASE, review.lease))
	_log(review.lease, "Rent review", review.name, f"Served {how.lower()} on {served_on}", review.reason)
	return review.name


@frappe.whitelist(methods=["POST"])
def record_acceptance(name: str, note: str, scan: str = "") -> str:
	"""Staff record the renter's written acceptance (a signed letter, a message): the review is binding."""
	_staff()
	review = frappe.get_doc(REVIEW, name)
	if review.status != SERVED:
		frappe.throw(_("Only a notice that has been served and not yet answered takes a recorded acceptance."))
	if len((note or "").strip()) < 3:
		frappe.throw(_("Say how the renter accepted (who, when, how)."))
	review.db_set({"status": ACCEPTED, "response": "Accepted", "responded_on": now_datetime(), "response_via": "Recorded by staff", "response_note": note.strip(), "decided_by": frappe.session.user,
	               **({"service_scan": review.service_scan or scan} if scan else {})})
	schedule.rebuild(frappe.get_doc(LEASE, review.lease))
	return ACCEPTED


def resend(review, lease):
	"""A fresh link (the old one stops working: only a hash is kept) mailed to the renter."""
	token = secrets.token_urlsafe(32)
	review.db_set("token_hash", _hash(token))
	_tell_renter(review, lease, token)


@frappe.whitelist(methods=["POST"])
def confirm(name: str, note: str) -> str:
	"""Staff confirm a review the renter objected to (after talking to them): it becomes binding."""
	_staff()
	review = frappe.get_doc(REVIEW, name)
	if review.status != OBJECTED:
		frappe.throw(_("Only a review the renter objected to is confirmed this way."))
	if len((note or "").strip()) < 3:
		frappe.throw(_("Say what was agreed or why it goes ahead."))
	review.db_set({"status": ACCEPTED, "decided_by": frappe.session.user, "decision_note": note.strip()})
	schedule.rebuild(frappe.get_doc(LEASE, review.lease))
	return ACCEPTED


@frappe.whitelist(methods=["POST"])
def withdraw(name: str, reason: str) -> str:
	"""Withdraw a review that is not in force yet. Rows it had changed (and that are not invoiced) go back to the rent they had."""
	_staff()
	review = frappe.get_doc(REVIEW, name)
	if review.status not in OPEN:
		frappe.throw(_("A review that is in force or already withdrawn cannot be withdrawn."))
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give a reason."))
	review.db_set({"status": WITHDRAWN, "decided_by": frappe.session.user, "decision_note": reason.strip()})
	schedule.rebuild(frappe.get_doc(LEASE, review.lease))
	_log(review.lease, "Rent review", review.name, "Withdrawn", reason)
	return WITHDRAWN


def daily(company: str | None = None) -> dict:
	"""Run before rent is invoiced.
	(1) An unopened notice: after `notice_unopened_alert_days` the office and the owner are alerted once and the renter gets a fresh link.
	(2) On the day before the first affected rent would be invoiced: with delivery shown and silence counting as acceptance, the notice becomes binding. With no delivery shown the rent goes
	    out at the old figure, and the office and the owner are alerted once to serve by hand; the review moves later when delivery is shown. With silence not counting, the office is alerted once.
	(3) A binding review whose date has come is marked Effective and recorded on the lease."""
	out = {"accepted": 0, "effective": 0, "alerted": 0, "resent": 0}
	for r in frappe.get_all(REVIEW, filters={"status": SERVED, **({"company": company} if company else {})}, pluck="name"):
		review = frappe.get_doc(REVIEW, r)
		lease = frappe.get_doc(LEASE, review.lease)
		if lease.status not in LIVE:
			continue
		days = frappe.db.get_value("Estate Settings", lease.company, "notice_unopened_alert_days")
		days = 3 if days in (None, "") else int(days)
		if not evidence_date(review) and not review.unopened_alert_on and getdate(add_days(review.notice_date, days)) <= getdate(today()) and not messages.held(lease.company):
			review.db_set("unopened_alert_on", today())
			_alert(review, lease, _("A rent notice for {unit} has not been opened"), _("The renter of {unit} has not opened rent review {name}. A fresh link has been sent; consider serving it by hand."))
			resend(review, lease)
			out["alerted"] += 1
			out["resent"] += 1
		if _threshold(review, lease) > getdate(today()):
			continue
		if evidence_date(review) and silence_accepts(lease.company):
			frappe.db.set_value(REVIEW, r, {"status": ACCEPTED, "response_via": "No objection after delivery", "decision_note": "Delivery shown and no objection before the rent was due to be invoiced"})
			schedule.rebuild(lease)
			out["accepted"] += 1
		elif not review.hand_alert_on and not messages.held(lease.company):
			review.db_set("hand_alert_on", today())
			text = (_("Rent review {name} for {unit} was not opened and no service by hand or post is recorded, so the first affected rent goes out at the old figure. Serve the notice by hand or post and record it (with a scan): the new rent then starts from the first period after delivery.")
			        if not evidence_date(review) else _("Rent review {name} for {unit} needs the renter's explicit Accept, or a recorded written acceptance: silence does not count in this estate's settings."))
			_alert(review, lease, _("Rent review for {unit} needs action"), text)
			out["alerted"] += 1
	for r in frappe.get_all(REVIEW, filters={"status": ACCEPTED, "effective_date": ["<=", today()], **({"company": company} if company else {})},
	                        fields=["name", "lease", "effective_date", "current_rent", "new_rent", "reason"]):
		frappe.db.set_value(REVIEW, r.name, {"status": EFFECTIVE, "effective_on_record": today()})
		_log(r.lease, "Rent", r.current_rent, r.new_rent, f"{r.name}: {r.reason}")
		out["effective"] += 1
	return out
