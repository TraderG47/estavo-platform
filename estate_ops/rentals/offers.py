"""Rent module R4d: renewal offers (rent spec 11). Staff send the terms; the renter accepts or declines through their personal link (after confirming who they are: `notice_gate`);
an acceptance makes the renewal lease as a Draft for staff to confirm; a decline alerts staff to start a quit notice or a move-out.

Draft -> Offered -> Accepted | Declined | Lapsed (nobody answered by the date the offer was open until), or Withdrawn. There is no acceptance by silence: a renewal is a new agreement.
Service by hand or post (with a scan) and a staff-recorded written acceptance work as for rent reviews, and an unopened offer alerts the office after the set days."""
import secrets

import frappe
from frappe import _
from frappe.utils import add_days, fmt_money, formatdate, getdate, now_datetime, today

from estate_ops.rentals import leases, messages, notice_gate, reviews, schedule
from estate_ops.rentals.leases import FREQUENCIES, LEASE

OFFER = "Renewal Offer"
DRAFT, OFFERED, ACCEPTED, DECLINED, LAPSED, WITHDRAWN = "Draft", "Offered", "Accepted", "Declined", "Lapsed", "Withdrawn"
OPEN = (DRAFT, OFFERED)
OFFER_DAYS = 14


def _staff():
	frappe.only_for(leases.STAFF + ("System Manager",))


def link(token: str) -> str:
	return f"{frappe.utils.get_url()}/renewal-offer/{token}"


def by_token(token: str | None):
	rows = frappe.get_all(OFFER, filters={"token_hash": reviews._hash(token)}, pluck="name") if token else []
	if not rows:
		raise frappe.PermissionError
	return frappe.get_doc(OFFER, rows[0])


@frappe.whitelist(methods=["POST"])
def create(lease: str, end_date: str, start_date: str | None = None, rent_amount: float | None = None, rent_frequency: str | None = None, note: str = "") -> str:
	"""A Draft offer to renew a lease that is running or has run out. The term starts the day after the lease ends unless a date is given, and must be a whole number of rent periods."""
	_staff()
	old = frappe.get_doc(LEASE, lease)
	if old.status not in (leases.ACTIVE, leases.EXPIRING, leases.NOTICE, leases.EXPIRED):
		frappe.throw(_("Only a lease that is running, or has run out, is offered a renewal."))
	if frappe.db.exists(OFFER, {"lease": lease, "status": ["in", OPEN + (ACCEPTED,)]}) or frappe.db.exists(LEASE, {"renewed_from": lease, "status": ["!=", leases.ENDED]}):
		frappe.throw(_("This lease already has a renewal offer or a renewal."))
	start = getdate(start_date) if start_date else getdate(add_days(old.end_date, 1))
	if start <= getdate(old.start_date):
		frappe.throw(_("The renewal must start after the lease it renews."))
	frequency = rent_frequency or old.rent_frequency
	if frequency not in FREQUENCIES:
		frappe.throw(_("Choose how often the rent is paid."))
	if getdate(end_date) <= start:
		frappe.throw(_("The new term must end after it starts."))
	ok, near = schedule.whole_term(start, end_date, frequency)
	if not ok:
		frappe.throw(_("The term must be a whole number of {0} periods, because rent is not prorated. With this start date the end date can be {1}.").format(frequency.lower(), " or ".join(str(d) for d in near if d)))
	rent = float(rent_amount) if rent_amount else reviews.rent_for(old, start)
	if rent <= 0:
		frappe.throw(_("The rent must be above zero."))
	doc = frappe.get_doc({"doctype": OFFER, "lease": lease, "company": old.company, "unit": old.unit, "status": DRAFT, "start_date": start, "end_date": getdate(end_date), "rent_amount": rent,
	                      "rent_frequency": frequency, "reason": (note or "").strip(), "issued_by": frappe.session.user})
	doc.insert(ignore_permissions=True)
	return doc.name


@frappe.whitelist(methods=["POST"])
def serve(name: str, open_days: int = OFFER_DAYS) -> str:
	"""Send the offer: the renter gets an e-mail with a personal link, open for `open_days` days (never past the start of the new term)."""
	_staff()
	doc = frappe.get_doc(OFFER, name)
	if doc.status != DRAFT:
		frappe.throw(_("Only a draft offer is sent."))
	token = secrets.token_urlsafe(32)
	until = min(getdate(add_days(today(), int(open_days))), getdate(add_days(doc.start_date, -1)))
	if until < getdate(today()):
		frappe.throw(_("The new term has already started: change its dates first."))
	doc.db_set({"status": OFFERED, "offered_on": today(), "valid_until": until, "token_hash": reviews._hash(token), "issued_by": frappe.session.user})
	doc.reload()
	_tell_renter(doc, token)
	reviews._log(doc.lease, "Renewal offer", "", f"{doc.name}: {fmt_money(doc.rent_amount, currency='NGN')} from {doc.start_date} to {doc.end_date}", doc.reason)
	return doc.name


def _tell_renter(doc, token):
	try:
		lease = frappe.get_doc(LEASE, doc.lease)
		email = reviews.renter_email(doc)
		if not email:
			return
		unit = frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit
		messages.send(lease.company, recipients=[email], subject=_("An offer to renew your tenancy of {0}").format(unit),
			message=_("<p>The estate offers to renew your tenancy of {0}. You can see the terms and answer here, until {1}: <a href='{2}'>{2}</a></p>").format(
				frappe.utils.escape_html(unit), formatdate(doc.valid_until, "d MMM yyyy"), link(token)))
	except Exception:
		frappe.log_error(title="Renewal offer e-mail was not sent", message=doc.name)


def page_state(token: str) -> dict:
	"""A bare visit shows only that an offer is waiting; the terms and the buttons only to a browser that confirmed it is the renter (`notice_gate`)."""
	try:
		doc = by_token(token)
	except frappe.PermissionError:
		return {"ok": False}
	lease = frappe.get_doc(LEASE, doc.lease)
	unit = frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit
	if not notice_gate.has_proof(doc):
		return {"ok": True, "stage": "code" if notice_gate.code_asked(doc) else "gate", "unit": unit, "email": notice_gate.masked(reviews.renter_email(doc))}
	return {"ok": True, "stage": "notice", "status": doc.status, "unit": unit, "start": formatdate(doc.start_date, "d MMMM yyyy"), "end": formatdate(doc.end_date, "d MMMM yyyy"),
	        "rent": fmt_money(doc.rent_amount, currency="NGN"), "frequency": doc.rent_frequency.lower(), "until": formatdate(doc.valid_until, "d MMMM yyyy"), "note": doc.reason,
	        "open": doc.status == OFFERED and getdate(doc.valid_until) >= getdate(today()), "answer": doc.response}


def confirm_opening(token: str, via: str) -> bool:
	doc = by_token(token)
	return False if doc.status in (WITHDRAWN,) else notice_gate.confirm_opening(doc, via)


def _make_renewal(doc, via: str, note: str = ""):
	new = leases.make_renewal(doc.lease, str(doc.start_date), str(doc.end_date), doc.rent_amount, doc.rent_frequency)
	doc.db_set({"status": ACCEPTED, "response": "Accepted", "responded_on": now_datetime(), "response_via": via, "response_note": note, "renewal_lease": new})
	reviews._log(doc.lease, "Renewal offer", doc.name, f"Accepted: renewal lease {new} (Draft) for staff to confirm", note)
	return new


def respond(token: str, answer: str, note: str = "", via: str = "Portal") -> str:
	"""The renter's answer. Accepting makes the renewal lease as a Draft for staff to confirm; declining alerts the office."""
	doc = by_token(token)
	if doc.status != OFFERED or getdate(doc.valid_until) < getdate(today()):
		frappe.throw(_("This offer has already been answered or is no longer open."))
	if answer not in ("accept", "decline"):
		frappe.throw(_("Choose Accept or Decline."))
	if answer == "accept":
		_make_renewal(doc, via, (note or "").strip())
		return ACCEPTED
	doc.db_set({"status": DECLINED, "response": "Declined", "responded_on": now_datetime(), "response_via": via, "response_note": (note or "").strip()})
	lease = frappe.get_doc(LEASE, doc.lease)
	reviews._alert(doc, lease, _("The renter declines the renewal of {unit}"), _("The renter of {unit} declines renewal offer {name}. Decide whether to start a quit notice or a move-out. "), extra=doc.response_note or "")
	return DECLINED


@frappe.whitelist(methods=["POST"])
def record_service(name: str, how: str, served_on: str, scan: str) -> str:
	_staff()
	if how not in ("By hand", "By post"):
		frappe.throw(_("Say whether it was served by hand or by post."))
	if not (scan or "").strip():
		frappe.throw(_("Attach the scan of the served copy: without it service is not recorded."))
	if getdate(served_on) > getdate(today()):
		frappe.throw(_("The service date cannot be in the future."))
	doc = frappe.get_doc(OFFER, name)
	if doc.status != OFFERED:
		frappe.throw(_("Only an offer that has been sent and not yet answered takes a record of service."))
	doc.db_set({"served_how": how, "served_on": getdate(served_on), "service_scan": scan})
	reviews._log(doc.lease, "Renewal offer", doc.name, f"Served {how.lower()} on {served_on}", doc.reason)
	return doc.name


@frappe.whitelist(methods=["POST"])
def record_acceptance(name: str, note: str, scan: str = "") -> str:
	"""Staff record the renter's written acceptance: the renewal lease is made as a Draft."""
	_staff()
	doc = frappe.get_doc(OFFER, name)
	if doc.status != OFFERED:
		frappe.throw(_("Only an offer that has been sent and not yet answered takes a recorded acceptance."))
	if len((note or "").strip()) < 3:
		frappe.throw(_("Say how the renter accepted (who, when, how)."))
	if scan:
		doc.db_set("service_scan", doc.service_scan or scan)
	return _make_renewal(doc, "Recorded by staff", note.strip())


@frappe.whitelist(methods=["POST"])
def withdraw(name: str, reason: str) -> str:
	_staff()
	doc = frappe.get_doc(OFFER, name)
	if doc.status not in OPEN:
		frappe.throw(_("Only an offer that has not been answered is withdrawn."))
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give a reason."))
	doc.db_set({"status": WITHDRAWN, "decided_by": frappe.session.user, "decision_note": reason.strip()})
	reviews._log(doc.lease, "Renewal offer", doc.name, "Withdrawn", reason)
	return WITHDRAWN


def daily(company: str | None = None) -> dict:
	"""(1) An offer still unopened after the set days alerts the office once and sends a fresh link. (2) An offer nobody answered by its date lapses, and the office is told once."""
	out = {"alerted": 0, "lapsed": 0}
	for name in frappe.get_all(OFFER, filters={"status": OFFERED, **({"company": company} if company else {})}, pluck="name"):
		doc = frappe.get_doc(OFFER, name)
		lease = frappe.get_doc(LEASE, doc.lease)
		days = frappe.db.get_value("Estate Settings", lease.company, "notice_unopened_alert_days")
		days = 3 if days in (None, "") else int(days)
		if not doc.opened_on and not doc.served_on and not doc.unopened_alert_on and getdate(add_days(doc.offered_on, days)) <= getdate(today()) and not messages.held(lease.company):
			doc.db_set("unopened_alert_on", today())
			reviews._alert(doc, lease, _("A renewal offer for {unit} has not been opened"), _("The renter of {unit} has not opened renewal offer {name}. A fresh link has been sent; consider serving it by hand."))
			token = secrets.token_urlsafe(32)
			doc.db_set("token_hash", reviews._hash(token))
			_tell_renter(doc, token)
			out["alerted"] += 1
		if getdate(doc.valid_until) < getdate(today()):
			doc.db_set("status", LAPSED)  # it lapses on its date whatever the master switch; the alert follows when messages are on (below)
	for name in frappe.get_all(OFFER, filters={"status": LAPSED, "lapse_alert_on": ["is", "not set"], **({"company": company} if company else {})}, pluck="name"):
		doc = frappe.get_doc(OFFER, name)
		lease = frappe.get_doc(LEASE, doc.lease)
		if not messages.held(lease.company):
			doc.db_set("lapse_alert_on", today())
			reviews._alert(doc, lease, _("The renewal offer for {unit} lapsed"), _("Renewal offer {name} for {unit} was not answered by {until}. Decide whether to offer again, serve a quit notice, or let the lease run out.").replace("{until}", str(doc.valid_until)))
			out["lapsed"] += 1
	return out
