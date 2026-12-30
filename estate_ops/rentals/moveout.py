"""Rent module R5b: a renter moves out (rent spec 10). Staff record the move-out date, the condition of the unit and the keys; ESTAVO makes the **move-out settlement statement**:
rent, late fees and levies still owed, the deposit held (as recorded on the lease), the agreed deductions, and the net (positive: the renter owes; negative: refundable). The deposit
itself is settled offline by whoever holds it; staff record how.

Recording the move-out ends the lease (Ended; the unit shows Vacant from the next day, derived from the lease records), stops rent periods that begin after the move-out date, and
completes the quit notice that was running. The statement can be refreshed and the deductions agreed until it is settled; settling is what the exit certificate (R5c) waits for."""
import frappe
from frappe import _
from frappe.utils import flt, fmt_money, formatdate, getdate, now_datetime, today

from estate_ops.rentals import leases, reviews, schedule
from estate_ops.rentals.leases import LEASE

MOVE = "Lease Move Out"
RECORDED, SETTLED = "Recorded", "Settled"
MOVABLE = (leases.ACTIVE, leases.EXPIRING, leases.NOTICE, leases.EXPIRED)


def _staff():
	frappe.only_for(leases.STAFF + ("System Manager",))


def move_out_date_of(lease_name: str):
	"""The date a renter moved out of a lease, or None: rent periods do not begin after it."""
	return frappe.db.get_value(MOVE, {"lease": lease_name}, "move_out_date", order_by="creation desc")


def outstanding(lease) -> dict:
	"""What the lease's renters still owe on this unit, in kobo-exact figures: rent, late fees, and levies and other charges."""
	renters = [r.customer for r in lease.renters]
	rent = fees = levies = occupation = 0.0
	if renters:
		for inv in frappe.get_all("Sales Invoice", filters={"docstatus": 1, "company": lease.company, "unit": lease.unit, "customer": ["in", renters], "outstanding_amount": [">", 0]},
		                          fields=["charge_kind", "outstanding_amount", "rent_late_fee", "use_and_occupation"]):
			amount = flt(inv.outstanding_amount)
			if inv.charge_kind == "Rent" and inv.use_and_occupation:
				occupation += amount  # holding over: not rent, and shown apart from it
			elif inv.charge_kind == "Rent" and inv.rent_late_fee:
				fees += amount
			elif inv.charge_kind == "Rent":
				rent += amount
			else:
				levies += amount
	return {"outstanding_rent": round(rent, 2), "outstanding_late_fees": round(fees, 2), "outstanding_use_occupation": round(occupation, 2), "outstanding_levies": round(levies, 2)}


def refresh(doc):
	"""Recompute the statement figures from the books and the deductions (never the other way round: nothing here changes an invoice)."""
	lease = frappe.get_doc(LEASE, doc.lease)
	figures = outstanding(lease)
	deductions = round(sum(flt(d.amount) for d in doc.get("deductions") or []), 2)
	deposit = flt(lease.get("deposit_amount"))
	net = round(sum(figures.values()) + deductions - deposit, 2)
	doc.db_set({**figures, "deductions_total": deductions, "deposit_held": deposit, "deposit_held_by": lease.get("deposit_held_by") or "", "net_amount": net})
	doc.reload()
	return doc


@frappe.whitelist(methods=["POST"])
def record(lease: str, move_out_date: str, condition_notes: str = "", keys_returned: int = 0, keys_note: str = "") -> str:
	"""Record that the renter has moved out. The lease ends, the unit is vacant from the next day, and the statement is made."""
	_staff()
	doc = frappe.get_doc(LEASE, lease)
	if doc.status not in MOVABLE:
		frappe.throw(_("Only a lease that is running, or has run out, records a move-out."))
	if frappe.db.exists(MOVE, {"lease": lease}):
		frappe.throw(_("A move-out is already recorded for this lease."))
	day = getdate(move_out_date)
	if day > getdate(today()):
		frappe.throw(_("The move-out date cannot be in the future: record it on the day the renter leaves."))
	if day < getdate(doc.start_date):
		frappe.throw(_("The move-out date cannot be before the lease started."))
	record_ = frappe.get_doc({"doctype": MOVE, "lease": lease, "company": doc.company, "unit": doc.unit, "status": RECORDED, "move_out_date": day, "condition_notes": (condition_notes or "").strip(),
	                          "keys_returned": 1 if int(keys_returned or 0) else 0, "keys_note": (keys_note or "").strip(), "recorded_by": frappe.session.user})
	record_.insert(ignore_permissions=True)
	from estate_ops.rentals import quits

	for name in frappe.get_all(quits.QUIT, filters={"lease": lease, "status": ["in", quits.RUNNING]}, pluck="name"):
		frappe.db.set_value(quits.QUIT, name, "status", quits.COMPLETED)
	leases._change_status(doc, leases.ENDED)
	doc.flags.terms_change = True
	doc.save(ignore_permissions=True)
	schedule.rebuild(frappe.get_doc(LEASE, lease))
	reviews._log(lease, "Move-out", "", f"{record_.name}: moved out {day}", condition_notes or "-")
	refresh(record_)
	return record_.name


@frappe.whitelist(methods=["POST"])
def set_deductions(name: str, rows) -> dict:
	"""Replace the agreed deductions (damage, unpaid utilities, ...) with notes, until the settlement is settled; the statement is refreshed."""
	_staff()
	doc = frappe.get_doc(MOVE, name)
	if doc.status != RECORDED:
		frappe.throw(_("A settled move-out is not changed."))
	rows = frappe.parse_json(rows) or []
	for r in rows:
		if not str(r.get("description") or "").strip() or flt(r.get("amount")) <= 0:
			frappe.throw(_("Each deduction needs a description and an amount above zero."))
	doc.set("deductions", [])
	for r in rows:
		doc.append("deductions", {"description": r["description"].strip(), "amount": flt(r["amount"])})
	doc.flags.ignore_permissions = True
	doc.save()
	return frappe._dict(refresh(frappe.get_doc(MOVE, name)).as_dict())


@frappe.whitelist(methods=["POST"])
def refresh_statement(name: str) -> dict:
	_staff()
	doc = frappe.get_doc(MOVE, name)
	if doc.status != RECORDED:
		frappe.throw(_("A settled move-out is not changed."))
	return frappe._dict(refresh(doc).as_dict())


def statement_html(doc) -> str:
	e = frappe.utils.escape_html
	lease = frappe.get_doc(LEASE, doc.lease)
	unit = frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit
	estate = frappe.db.get_value("Estate Settings", lease.company, "estate_display_name") or lease.company
	renter = frappe.db.get_value("Customer", lease.billing_customer, "customer_name") or lease.billing_customer
	money = lambda v: fmt_money(v, currency="NGN")  # noqa: E731
	lines = [("Rent still owed", doc.outstanding_rent), ("Late fees still owed", doc.outstanding_late_fees), ("Use and occupation still owed (holding over; not rent)", doc.outstanding_use_occupation), ("Levies and other charges still owed", doc.outstanding_levies)]
	lines += [(f"Deduction: {d.description}", d.amount) for d in doc.deductions]
	lines.append((f"Less: deposit held{' by ' + doc.deposit_held_by if doc.deposit_held_by else ''}", -flt(doc.deposit_held)))
	rows = "".join(f"<tr><td>{e(str(a))}</td><td style='text-align:right'>{money(b)}</td></tr>" for a, b in lines)
	verdict = _("The renter owes {0}.").format(money(doc.net_amount)) if flt(doc.net_amount) > 0 else (_("{0} is refundable to the renter.").format(money(-flt(doc.net_amount))) if flt(doc.net_amount) < 0 else _("Nothing is owed either way."))
	settled = f"<p>Settled on {formatdate(doc.settled_on, 'd MMMM yyyy')}: {e(doc.settled_how or '')}</p>" if doc.status == SETTLED else "<p>This statement is not final until it is marked settled.</p>"
	return (f"<html><body style='font-family:sans-serif;font-size:13px'><h2>{e(estate)}</h2><h3>Move-out settlement statement</h3><p>Renter: {e(renter)}<br>Unit: {e(unit)}<br>"
	        f"Moved out: {formatdate(doc.move_out_date, 'd MMMM yyyy')}<br>Reference: {e(doc.name)}</p><table width='100%' border='0' cellpadding='4'>{rows}"
	        f"<tr><td><b>Net</b></td><td style='text-align:right'><b>{money(doc.net_amount)}</b></td></tr></table><p>{verdict}</p>{settled}</body></html>")


@frappe.whitelist()
def statement_pdf(name: str) -> str:
	"""The statement as a PDF (a private file attached to the move-out); the figures are refreshed first while it is not settled."""
	_staff()
	from frappe.utils.pdf import get_pdf

	doc = frappe.get_doc(MOVE, name)
	if doc.status == RECORDED:
		refresh(doc)
	f = frappe.get_doc({"doctype": "File", "file_name": f"{doc.name}-statement.pdf", "content": get_pdf(statement_html(doc)), "is_private": 1, "attached_to_doctype": MOVE, "attached_to_name": doc.name})
	f.insert(ignore_permissions=True)
	doc.db_set("statement_file", f.file_url)
	return f.file_url


@frappe.whitelist(methods=["POST"])
def settle(name: str, how: str) -> str:
	"""Mark the settlement settled: how the deposit and any balance were dealt with (offline, by whoever holds the deposit)."""
	_staff()
	doc = frappe.get_doc(MOVE, name)
	if doc.status != RECORDED:
		frappe.throw(_("This move-out is already settled."))
	if len((how or "").strip()) < 3:
		frappe.throw(_("Say how the deposit and any balance were settled."))
	refresh(doc)
	doc.db_set({"status": SETTLED, "settled_on": today(), "settled_how": how.strip(), "settled_by": frappe.session.user})
	reviews._log(doc.lease, "Move-out settled", doc.name, f"Net {doc.net_amount}", how)
	return SETTLED
