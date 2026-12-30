"""Rent module R3a: the rent schedule (rent spec 6). One Rent Schedule row per rent period across a lease's term, made when the lease is activated.

* **Periods are anchored to the lease start**, so no proration: period k begins `k x months` after the start (always counted from the start date itself, so a lease that
  begins on the 31st has periods on the 28th/30th/31st as the month allows, and never drifts). A period ends the day before the next begins.
* **The rent is due on the first day of the period** (rent in advance). The invoicing job (R3b) raises the invoice `invoice_lead_days` earlier.
* **A term is a whole number of periods.** Activation is refused otherwise, naming the nearest end dates that fit, because nothing is prorated. A lease that ends EARLY
  keeps the period it is in (it was billed in advance) and its later periods are Stopped. Rows are records: never deleted, only Stopped.
* `rebuild` is idempotent and the one function that changes rows: activation, Change terms and (R4) a rent review call it. It never touches a row that has an invoice."""
import frappe
from frappe import _
from frappe.utils import add_days, add_months, date_diff, getdate

ROW = "Rent Schedule"
SCHEDULED, INVOICED, PART, PAID, OVERDUE, WRITTEN_OFF, STOPPED = "Scheduled", "Invoiced", "Part paid", "Paid", "Overdue", "Written off", "Stopped"
OPEN = (SCHEDULED, INVOICED, PART, OVERDUE)  # rows that still carry a debt or a future charge


def months_in(frequency: str) -> int:
	from estate_ops.rentals.leases import FREQUENCIES

	return FREQUENCIES[frequency]


def periods(start, end, frequency: str) -> list:
	"""[(sequence, period_start, period_end)] for every period that BEGINS on or before `end`. The last may run past `end` (a lease that ends early keeps its period)."""
	start, end, n, out, k = getdate(start), getdate(end), months_in(frequency), [], 0
	while True:
		begin = add_months(start, k * n)
		if getdate(begin) > end:
			return out
		out.append((k + 1, getdate(begin), add_days(add_months(start, (k + 1) * n), -1)))
		k += 1
		if k > 1200:  # a 100-year monthly lease is a typing mistake
			frappe.throw(_("That is too many rent periods: check the dates."))


def whole_term(start, end, frequency: str) -> tuple:
	"""(True, None) when the term is a whole number of periods, else (False, (the nearest whole end before, the nearest after))."""
	rows = periods(start, end, frequency)
	last_end = getdate(rows[-1][2]) if rows else None
	if last_end == getdate(end):
		return True, None
	before = getdate(rows[-2][2]) if len(rows) > 1 else None
	return False, (before, last_end)


def require_whole_term(lease):
	ok, near = whole_term(lease.start_date, lease.end_date, lease.rent_frequency)
	if not ok:
		before, after = near
		fits = " or ".join(str(d) for d in (before, after) if d)
		frappe.throw(_("The term must be a whole number of {0} periods, because rent is not prorated. With this start date the end date can be {1}.").format(
			lease.rent_frequency.lower(), fits))


def rows_of(lease: str) -> list:
	return frappe.get_all(ROW, filters={"lease": lease}, fields=["name", "sequence", "period_start", "period_end", "due_date", "rent_amount", "status", "invoice"], order_by="sequence")


def _rent_for(lease, period_start) -> float:
	"""The lease's rent for a period, after any rent review that is binding (R4a)."""
	from estate_ops.rentals import reviews

	return reviews.rent_for(lease, period_start)


def rebuild(lease) -> dict:
	"""Bring the lease's rows in line with its terms. Idempotent. Rows with an invoice keep their rent and dates; unbilled rows follow the lease; unbilled rows past the
	end become Stopped (and come back to Scheduled if the lease is extended). Returns {"made": n, "stopped": n, "restored": n, "updated": n}."""
	have = {r.sequence: r for r in rows_of(lease.name)}
	made = stopped = restored = updated = 0
	from estate_ops.rentals import quits

	quit_day = quits.quit_date_of(lease.name)  # no rent period begins after the quit date (the one it falls in is kept: rent is billed in advance)
	last = min(getdate(lease.end_date), getdate(quit_day)) if quit_day else lease.end_date
	from estate_ops.rentals import moveout

	gone = moveout.move_out_date_of(lease.name)  # the renter has left: no period begins after that day
	if gone:
		last = min(getdate(last), getdate(gone))
	target = {seq: (a, b) for seq, a, b in periods(lease.start_date, last, lease.rent_frequency)}
	for seq, (begin, finish) in target.items():
		row = have.get(seq)
		if not row:
			frappe.get_doc({"doctype": ROW, "lease": lease.name, "company": lease.company, "unit": lease.unit, "sequence": seq, "period_start": begin, "period_end": finish,
			                "due_date": begin, "rent_amount": _rent_for(lease, begin), "status": SCHEDULED}).insert(ignore_permissions=True)
			made += 1
			continue
		if row.invoice or row.status not in (SCHEDULED, STOPPED):
			continue  # billed: it keeps what it was billed
		changes = {}
		if row.status == STOPPED:
			changes["status"] = SCHEDULED
			restored += 1
		if getdate(row.period_start) != begin or getdate(row.period_end) != finish:
			changes.update({"period_start": begin, "period_end": finish, "due_date": begin})
		if float(row.rent_amount or 0) != _rent_for(lease, begin):
			changes["rent_amount"] = _rent_for(lease, begin)
		if changes:
			frappe.db.set_value(ROW, row.name, changes)
			updated += 1
	for seq, row in have.items():
		if seq not in target and row.status == SCHEDULED and not row.invoice:
			frappe.db.set_value(ROW, row.name, "status", STOPPED)
			stopped += 1
	return {"made": made, "stopped": stopped, "restored": restored, "updated": updated}


def billed(lease_name: str) -> bool:
	"""Has any row been invoiced (or paid, or written off)? Then the frequency can no longer change: the periods are anchored."""
	return bool(frappe.db.exists(ROW, {"lease": lease_name, "status": ["not in", (SCHEDULED, STOPPED)]}) or frappe.db.exists(ROW, {"lease": lease_name, "invoice": ["is", "set"]}))


def summary(lease_name: str) -> dict:
	rows = rows_of(lease_name)
	return {"periods": len(rows), "invoiced": sum(1 for r in rows if r.invoice), "paid": sum(1 for r in rows if r.status == PAID),
	        "next_due": next((str(r.due_date) for r in rows if r.status == SCHEDULED), None), "days_left": date_diff(rows[-1].period_end, getdate()) if rows else None}
