"""Rent module R5c: the Certificate of Exit (rent spec 10). When the move-out is recorded and the settlement is settled, a certificate is issued to the renter: a PDF with a unique number
and a QR code that opens a public page confirming ONLY that it is genuine (number, name, unit, dates, never amounts). Sent to the renter by e-mail and kept with the lease documents.

If money is still owed (the net of the settlement is above zero and the renter has not paid it) staff choose: **block** (the default: no certificate until the balance is cleared) or **issue
with the balance** marked on it, with a reason recorded. Withdrawing a certificate makes the public page say it can no longer be confirmed."""
import secrets

import frappe
from frappe import _
from frappe.utils import flt, fmt_money, formatdate, getdate, now_datetime, today

from estate_ops.rentals import leases, moveout, reviews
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
	"""'issue', 'issue with a balance' or 'block' for a settled move-out."""
	if owed(move) <= 0:
		return "issue"
	if issue_with_balance:
		if len((reason or "").strip()) < 3:
			frappe.throw(_("Give the reason for issuing the certificate with a balance still owed."))
		return "issue with a balance"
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


def issue(move, with_balance: bool, reason: str = "") -> str:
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
	if choice == "block":
		return {"status": "Settled", "certificate": None, "blocked": True, "owed": owed(move)}
	return {"status": "Settled", "certificate": issue(move, choice == "issue with a balance", reason), "blocked": False, "owed": owed(move)}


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
		frappe.throw(_("{0} is still owed: record that it was paid, or issue the certificate with the balance and a reason.").format(fmt_money(owed(move), currency="NGN")))
	return issue(move, choice == "issue with a balance", reason)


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
