"""Rent module R5c: the Certificate of Exit (rent spec 10). When the move-out is recorded and the settlement is settled, a certificate is issued to the renter: a PDF with a unique number
and a QR code that opens a public page confirming ONLY that it is genuine (number, name, unit, dates, never amounts). Sent to the renter by e-mail and kept with the lease documents.

If money is still owed (the net of the settlement is above zero and the renter has not paid it) staff choose: **block** (the default: no certificate until the balance is cleared) or **issue
with the balance** marked on it, with a reason recorded. Withdrawing a certificate makes the public page say it can no longer be confirmed."""
import secrets

import frappe
from frappe import _
from frappe.utils import flt, fmt_money, formatdate, getdate, now_datetime, today

from estate_ops import approvals
from estate_ops.rentals import leases, moveout, owners, reviews
from estate_ops.rentals.leases import LEASE

CERT = "Exit Certificate"
ISSUED, WITH_BALANCE, WITHDRAWN = "Issued", "Issued with a balance", "Withdrawn"


def _staff():
	frappe.only_for(leases.STAFF + ("System Manager",))


def check_link(code: str) -> str:
	return f"{frappe.utils.get_url()}/exit-check/{code}"


def owed(move) -> float:
	"""What the renter still owes at settlement: the net, unless they have paid it."""
	return 0.0 if move.balance_cleared else max(flt(move.net_amount), 0.0)


def decide(move, issue_with_balance: bool, reason: str) -> str:
	"""'issue', 'ask' (issue with the balance, once approved) or 'block' for a settled move-out."""
	if owed(move) <= 0:
		return "issue"
	if issue_with_balance:
		if len((reason or "").strip()) < 3:
			frappe.throw(_("Give the reason for issuing the certificate with a balance still owed."))
		return "ask"  # issuing while money is owed needs an approval (below)
	return "block"


def qr_data_uri(url: str) -> str:
	try:
		import pyqrcode

		return "data:image/png;base64," + pyqrcode.create(url).png_as_base64_str(scale=4)
	except Exception:
		return ""


def certificate_html(cert, url: str) -> str:
	e = frappe.utils.escape_html
	estate = frappe.db.get_value("Estate Settings", cert.company, "estate_display_name") or cert.company
	qr = qr_data_uri(url)
	balance = f"<p><b>Outstanding balance: {fmt_money(cert.balance_amount, currency='NGN')}</b></p>" if cert.status == WITH_BALANCE else ""
	return (f"<html><body style='font-family:sans-serif;font-size:13px'><h2>{e(estate)}</h2><h3>Certificate of Exit</h3><p>Number: <b>{e(cert.name)}</b></p>"
	        f"<p>This certifies that <b>{e(cert.renter_name or '')}</b> vacated <b>{e(cert.unit_name or '')}</b> on {formatdate(cert.move_out_date, 'd MMMM yyyy')}, "
	        f"the tenancy having run from {formatdate(cert.tenancy_start, 'd MMMM yyyy')} to {formatdate(cert.tenancy_end, 'd MMMM yyyy')}.</p>{balance}"
	        f"<p>Issued on {formatdate(today(), 'd MMMM yyyy')}. Anyone can confirm that this certificate is genuine at {e(url)}</p>"
	        f"{'<img src=' + chr(34) + qr + chr(34) + ' width=120>' if qr else ''}</body></html>")


def issue(move, with_balance: bool = False, reason: str = "") -> str:
	"""Make the certificate for a settled move-out (and send it)."""
	from frappe.utils.pdf import get_pdf

	lease = frappe.get_doc(LEASE, move.lease)
	code = secrets.token_urlsafe(9)
	cert = frappe.get_doc({"doctype": CERT, "lease": lease.name, "move_out": move.name, "company": lease.company, "unit": lease.unit, "status": WITH_BALANCE if with_balance else ISSUED,
	                       "renter_name": frappe.db.get_value("Customer", lease.billing_customer, "customer_name") or lease.billing_customer,
	                       "unit_name": frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit, "tenancy_start": lease.start_date, "tenancy_end": lease.end_date,
	                       "move_out_date": move.move_out_date, "balance_amount": owed(move) if with_balance else 0, "balance_reason": (reason or "").strip() if with_balance else "",
	                       "check_code": code, "issued_by": frappe.session.user, "issued_on": now_datetime()})
	cert.insert(ignore_permissions=True)
	f = frappe.get_doc({"doctype": "File", "file_name": f"{cert.name}.pdf", "content": get_pdf(certificate_html(cert, check_link(code))), "is_private": 1, "attached_to_doctype": CERT,
	                    "attached_to_name": cert.name, "attached_to_field": "certificate_file"})
	f.insert(ignore_permissions=True)
	cert.db_set("certificate_file", f.file_url)
	frappe.get_doc({"doctype": "Lease Document", "lease": lease.name, "doc_type": "Exit certificate", "file": f.file_url, "signed_on": today()}).insert(ignore_permissions=True)
	frappe.db.set_value(moveout.MOVE, move.name, "certificate", cert.name)
	reviews._log(lease.name, "Exit certificate", "", f"{cert.name} issued{' with a balance' if with_balance else ''}", reason or "-")
	_send(cert, lease, f)
	return cert.name


def _send(cert, lease, pdf):
	try:
		email = frappe.db.get_value("Customer", lease.billing_customer, "email_id")
		if email:
			frappe.sendmail(recipients=[email], subject=_("Your certificate of exit {0}").format(cert.name), attachments=[{"fname": pdf.file_name, "fcontent": pdf.get_content()}],
				message=_("<p>Your certificate of exit for {0} is attached.</p>").format(frappe.utils.escape_html(cert.unit_name or "")))
	except Exception:
		frappe.log_error(title="Exit certificate e-mail was not sent", message=cert.name)


@frappe.whitelist(methods=["POST"])
def settle_and_certify(name: str, how: str, balance_cleared: int = 0, issue_with_balance: int = 0, reason: str = "") -> dict:
	"""Settle a move-out and issue the certificate if the rules allow: nothing owed (or paid), or issued with the balance and a reason; otherwise it is blocked until `issue_certificate`."""
	_staff()
	move = frappe.get_doc(moveout.MOVE, name)
	if move.status != moveout.RECORDED:
		frappe.throw(_("This move-out is already settled."))
	moveout.refresh(move)
	if int(balance_cleared or 0):
		move.db_set("balance_cleared", 1)
		move.reload()
	choice = decide(move, bool(int(issue_with_balance or 0)), reason)
	moveout.settle(name, how)
	move.reload()
	if choice == "ask":
		return {"status": "Settled", "certificate": None, "blocked": True, "pending": ask(move, reason), "owed": owed(move)}
	if choice == "block":
		return {"status": "Settled", "certificate": None, "blocked": True, "owed": owed(move)}
	return {"status": "Settled", "certificate": issue(move), "blocked": False, "owed": owed(move)}


@frappe.whitelist(methods=["POST"])
def issue_certificate(name: str, balance_cleared: int = 0, issue_with_balance: int = 0, reason: str = "") -> str:
	"""Release a blocked certificate once the balance is cleared, or issue it with the balance and a reason."""
	_staff()
	move = frappe.get_doc(moveout.MOVE, name)
	if move.status != moveout.SETTLED or move.certificate:
		frappe.throw(_("Only a settled move-out without a certificate is issued one."))
	if int(balance_cleared or 0):
		move.db_set("balance_cleared", 1)
		move.reload()
	choice = decide(move, bool(int(issue_with_balance or 0)), reason)
	if choice == "block":
		frappe.throw(_("{0} is still owed: record that it was paid, or ask for the certificate to be issued with the balance (with a reason).").format(fmt_money(owed(move), currency="NGN")))
	if choice == "ask":
		return ask(move, reason)
	return issue(move)


@frappe.whitelist(methods=["POST"])
def withdraw(name: str, reason: str) -> str:
	_staff()
	cert = frappe.get_doc(CERT, name)
	if cert.status == WITHDRAWN:
		frappe.throw(_("This certificate is already withdrawn."))
	if len((reason or "").strip()) < 3:
		frappe.throw(_("Give a reason."))
	cert.db_set({"status": WITHDRAWN, "withdrawn_note": reason.strip()})
	reviews._log(cert.lease, "Exit certificate", cert.name, "Withdrawn", reason)
	return WITHDRAWN


def verify(code: str) -> dict:
	"""For the public page: genuine or not, and only the number, name, unit and dates. Never an amount, and never whether a balance was owed."""
	rows = frappe.get_all(CERT, filters={"check_code": code}, fields=["name", "status", "renter_name", "unit_name", "tenancy_start", "tenancy_end", "move_out_date"]) if code else []
	if not rows:
		return {"ok": False}
	c = rows[0]
	if c.status == WITHDRAWN:
		return {"ok": True, "genuine": False}
	return {"ok": True, "genuine": True, "number": c.name, "renter": c.renter_name, "unit": c.unit_name, "from": formatdate(c.tenancy_start, "d MMMM yyyy"), "to": formatdate(c.tenancy_end, "d MMMM yyyy"),
	        "moved_out": formatdate(c.move_out_date, "d MMMM yyyy")}


# -- issuing while money is owed needs an approval ------------------------------------------------------------------------------------------------
def rental_business() -> bool:
	from estate_ops import features

	return features.tenant_type() == "rental"


def primary_owner_of(lease_name: str):
	lease = frappe.get_doc(LEASE, lease_name)
	building = frappe.db.get_value("Unit", lease.unit, "building")
	return next((o["owner"] for o in owners.owners_of(building, today()) if o["role"] == "primary"), None) if building else None


def staff_may_decide():
	"""For a rental business the primary owner decides (on their own screen); the Estate President's approval screen refuses it."""
	if rental_business():
		frappe.throw(_("In a rental business the building's primary owner approves this, in their owner portal."), frappe.PermissionError)


def ask(move, reason: str) -> str:
	"""A request to issue the certificate with the balance. Only one at a time; the settlement stays recorded and the certificate waits."""
	if frappe.db.exists(approvals.DOCTYPE, {"reference_doctype": moveout.MOVE, "reference_name": move.name, "kind": approvals.EXIT_BALANCE, "status": approvals.PENDING}):
		frappe.throw(_("A request to issue this certificate with a balance is already waiting for a decision."))
	amount = owed(move)
	unit = frappe.db.get_value("Unit", move.unit, "unit_name") or move.unit
	who = _("the building's primary owner") if rental_business() else _("the Estate President")
	name = approvals._create(approvals.EXIT_BALANCE, move.company, move, amount, f"Issue the certificate of exit for {unit} with {fmt_money(amount, currency='NGN')} still owed: {(reason or '').strip()}",
	                         payload={"move_out": move.name, "reason": (reason or "").strip(), "owed": amount, "owner": primary_owner_of(move.lease), "decider": "owner" if rental_business() else "president"}, commit=False)
	if rental_business():
		_tell_owner_to_decide(move, amount, reason)
	frappe.msgprint(_("Sent to {0} for approval. The certificate is issued only when it is approved.").format(who), alert=True)
	return name


def _tell_owner_to_decide(move, amount, reason):
	owner = primary_owner_of(move.lease)
	to = owner and frappe.db.get_value("Customer", owner, "email_id")
	unit = frappe.db.get_value("Unit", move.unit, "unit_name") or move.unit
	try:
		if to:
			frappe.sendmail(recipients=[to], subject=_("A certificate of exit for {0} needs your approval").format(unit),
				message=_("<p>The renter of {0} has moved out with {1} still owed. The estate office asks to issue the certificate of exit with the balance marked on it. Reason: {2}. Please decide in your owner portal.</p>").format(
					frappe.utils.escape_html(unit), fmt_money(amount, currency="NGN"), frappe.utils.escape_html(reason or "")))
	except Exception:
		frappe.log_error(title="Exit certificate: the owner could not be told to decide", message=move.name)


def apply_approved(req):
	"""The request was approved: issue the certificate with the balance and the recorded reason, and tell the primary owner."""
	data = frappe.parse_json(req.payload) or {}
	move = frappe.get_doc(moveout.MOVE, data["move_out"])
	if move.certificate:
		frappe.throw(_("This move-out already has a certificate."))
	cert = issue(move, True, data.get("reason") or "")
	frappe.db.set_value("Exit Certificate", cert, "balance_reason", f"{data.get('reason') or ''} (approved by {frappe.session.user})"[:500])
	_tell_owner_issued(move, cert, data)
	return cert


def _tell_owner_issued(move, cert, data):
	owner = data.get("owner") or primary_owner_of(move.lease)
	to = owner and frappe.db.get_value("Customer", owner, "email_id")
	unit = frappe.db.get_value("Unit", move.unit, "unit_name") or move.unit
	try:
		if to:
			frappe.sendmail(recipients=[to], subject=_("A certificate of exit was issued for {0} with a balance owed").format(unit),
				message=_("<p>Certificate {0} for {1} was issued with {2} still owed, approved by {3}. Reason: {4}.</p>").format(
					cert, frappe.utils.escape_html(unit), fmt_money(data.get("owed") or 0, currency="NGN"), frappe.utils.escape_html(frappe.session.user), frappe.utils.escape_html(data.get("reason") or "")))
	except Exception:
		frappe.log_error(title="Exit certificate: the owner could not be told", message=cert)


def waiting_for_owner(user: str | None = None) -> list:
	"""Requests to issue a certificate with a balance that wait for this user as primary owner (rental businesses)."""
	if not rental_business():
		return []
	from estate_ops.portal import landlord, self_dealing

	user = user or frappe.session.user
	mine = set()
	for contact in landlord.contacts_of_user(user):
		mine |= self_dealing.customers_of_contact(contact)
	rows = []
	for r in frappe.get_all(approvals.DOCTYPE, filters={"kind": approvals.EXIT_BALANCE, "status": approvals.PENDING}, fields=["name", "summary", "amount", "payload", "requested_on"]):
		data = frappe.parse_json(r.payload) or {}
		if data.get("owner") in mine:
			rows.append({"name": r.name, "summary": r.summary, "amount": r.amount, "reason": data.get("reason"), "requested_on": r.requested_on})
	return rows


@frappe.whitelist()
def owner_decide(name: str, decision: str, reason: str = ""):
	"""The building's primary owner approves or rejects issuing the certificate with the balance."""
	req = frappe.get_doc(approvals.DOCTYPE, name, for_update=True)
	if req.kind != approvals.EXIT_BALANCE or req.status != approvals.PENDING:
		frappe.throw(_("This request is not waiting for a decision."))
	if req.name not in {r["name"] for r in waiting_for_owner()}:
		frappe.throw(_("Only the primary owner of this property can decide."), frappe.PermissionError)
	if decision not in ("Approve", "Reject"):
		frappe.throw(_("Choose Approve or Reject."))
	if decision == "Reject" and len((reason or "").strip()) < 3:
		frappe.throw(_("Give the reason."))
	req.decided_by, req.decided_on, req.decision_reason, req.decided_as = frappe.session.user, now_datetime(), (reason or "")[:500], "Primary owner"
	if decision == "Approve":
		apply_approved(req)
		req.status = approvals.APPLIED
	else:
		req.status = approvals.REJECTED
	req.flags.ignore_permissions = True
	req.save()
	approvals._tell(req)
	return req.status
