"""Rent module R6a: the rental reports (rent spec 12): the occupancy board, the vacancy report, the rent roll, rent arrears by age, the lease calendar (expiries, quit notices, rent reviews, renewal offers) and
the occupancy rate with its monthly snapshot. They only read: nothing here changes a record."""
import frappe
from frappe import _
from frappe.utils import add_days, add_months, date_diff, flt, get_last_day, getdate, today

from estate_ops.rentals import leases, occupancy, quits, reviews, schedule

ROLES = ("Estate President", "Estate Administrator", "Estate Office", "Finance Office", "Auditor", "System Manager")
AGES = (("0-30 days", 0, 30), ("31-60 days", 31, 60), ("61-90 days", 61, 90), ("Over 90 days", 91, 10**6))


def _col(fieldname, label, fieldtype="Data", width=130, options=None):
	return {"fieldname": fieldname, "label": _(label), "fieldtype": fieldtype, "width": width, **({"options": options} if options else {})}


def _units(f):
	filters = {"lettable": 1}
	if f.get("company"):
		filters["company"] = f.company
	if f.get("building"):
		filters["building"] = f.building
	return frappe.get_all("Unit", filters=filters, fields=["name", "unit_name", "building", "asking_rent", "asking_frequency", "vacant_since", "unavailable", "unavailable_from", "unavailable_to"], order_by="building, unit_name")


def _live_lease(unit_name: str, day=None):
	"""The lease that holds the unit on a day (running, on notice or run out), newest first."""
	rows = frappe.get_all(leases.LEASE, filters={"unit": unit_name, "status": ["in", (leases.ACTIVE, leases.EXPIRING, leases.NOTICE, leases.EXPIRED)]},
	                      fields=["name", "status", "start_date", "end_date", "rent_amount", "rent_frequency", "billing_customer"], order_by="start_date desc")
	day = getdate(day or today())
	for r in rows:
		if getdate(r.start_date) <= day or r.status in (leases.NOTICE, leases.EXPIRED):
			return r
	return rows[0] if rows else None


def _renter_name(customer):
	return (frappe.db.get_value("Customer", customer, "customer_name") if customer else "") or ""


# -- occupancy board, vacancy ----------------------------------------------------------------------------------------------------------------
def occupancy_board(f):
	columns = [_col("unit", "Unit", "Link", 150, "Unit"), _col("building", "Building", "Link", 150, "Building"), _col("status", "Status", "Data", 110), _col("renter", "Renter", "Data", 180),
	           _col("ends", "Lease ends or quit date", "Date", 140), _col("rent", "Rent (₦)", "Currency", 120), _col("frequency", "Paid", "Data", 90), _col("days_vacant", "Days vacant", "Int", 100)]
	rows = []
	for u in _units(f):
		unit = frappe.get_doc("Unit", u.name)
		status = occupancy.status_of(unit)
		lease = _live_lease(u.name)
		row = {"unit": u.name, "building": u.building, "status": status, "renter": "", "ends": None, "rent": None, "frequency": "", "days_vacant": None}
		if lease and status in (occupancy.OCCUPIED, occupancy.NOTICE, occupancy.HOLDING, occupancy.RESERVED):
			quit_day = quits.quit_date_of(lease.name)
			row.update({"renter": _renter_name(lease.billing_customer), "ends": quit_day or lease.end_date, "rent": reviews.current_rent(frappe._dict(lease, name=lease.name)), "frequency": lease.rent_frequency})
		elif status == occupancy.VACANT:
			row.update({"rent": u.asking_rent, "frequency": u.asking_frequency or "", "days_vacant": date_diff(today(), u.vacant_since) if u.vacant_since else None})
		rows.append(row)
	return columns, rows


def vacancy_report(f):
	columns = [_col("unit", "Unit", "Link", 150, "Unit"), _col("building", "Building", "Link", 150, "Building"), _col("vacant_since", "Vacant since", "Date", 120), _col("days_vacant", "Days vacant", "Int", 100),
	           _col("asking_rent", "Asking rent (₦)", "Currency", 130), _col("asking_frequency", "Paid", "Data", 100), _col("lost", "Rent lost so far (₦, estimate)", "Currency", 170)]
	months = {"monthly": 1, "quarterly": 3, "half-yearly": 6, "yearly": 12}
	rows = []
	for u in _units(f):
		unit = frappe.get_doc("Unit", u.name)
		if occupancy.status_of(unit) != occupancy.VACANT:
			continue
		days = date_diff(today(), u.vacant_since) if u.vacant_since else None
		per_month = flt(u.asking_rent) / months.get(u.asking_frequency or "", 1) if u.asking_rent else 0
		rows.append({"unit": u.name, "building": u.building, "vacant_since": u.vacant_since, "days_vacant": days, "asking_rent": u.asking_rent, "asking_frequency": u.asking_frequency or "",
		             "lost": round(per_month * days / 30.4375, 2) if days is not None and per_month else None})
	rows.sort(key=lambda r: -(r["days_vacant"] or 0))
	return columns, rows


# -- rent roll, arrears ----------------------------------------------------------------------------------------------------------------------
def rent_roll(f):
	columns = [_col("lease", "Lease", "Link", 120, "Lease"), _col("unit", "Unit", "Link", 140, "Unit"), _col("renter", "Renter", "Data", 180), _col("rent", "Rent (₦)", "Currency", 120), _col("frequency", "Paid", "Data", 100),
	           _col("next_due", "Next due", "Date", 110), _col("ends", "Ends", "Date", 110), _col("status", "Status", "Data", 110), _col("deposit", "Deposit (₦)", "Currency", 120)]
	filters = {"status": ["in", leases.LIVE]}
	if f.get("company"):
		filters["company"] = f.company
	rows = []
	for l in frappe.get_all(leases.LEASE, filters=filters, fields=["name", "unit", "billing_customer", "rent_frequency", "end_date", "status", "deposit_amount", "company"], order_by="unit"):
		if f.get("building") and frappe.db.get_value("Unit", l.unit, "building") != f.building:
			continue
		lease = frappe.get_doc(leases.LEASE, l.name)
		nxt = next((r.due_date for r in schedule.rows_of(l.name) if r.status in (schedule.SCHEDULED, schedule.INVOICED, schedule.PART, schedule.OVERDUE)), None)
		rows.append({"lease": l.name, "unit": l.unit, "renter": _renter_name(l.billing_customer), "rent": reviews.current_rent(lease), "frequency": l.rent_frequency, "next_due": nxt,
		             "ends": quits.quit_date_of(l.name) or l.end_date, "status": l.status, "deposit": l.deposit_amount})
	return columns, rows


def age_band(days_overdue: int) -> str:
	return next(name for name, lo, hi in AGES if lo <= max(days_overdue, 0) <= hi)


def rent_arrears(f):
	columns = [_col("renter", "Renter", "Link", 200, "Customer"), _col("unit", "Unit", "Link", 140, "Unit")] + [_col(f"b{i}", name, "Currency", 120) for i, (name, _lo, _hi) in enumerate(AGES)] + [_col("total", "Total owed (₦)", "Currency", 130)]
	filters = {"docstatus": 1, "charge_kind": "Rent", "outstanding_amount": [">", 0], "due_date": ["<", today()]}
	if f.get("company"):
		filters["company"] = f.company
	by = {}
	for inv in frappe.get_all("Sales Invoice", filters=filters, fields=["customer", "unit", "outstanding_amount", "due_date"]):
		if f.get("building") and frappe.db.get_value("Unit", inv.unit, "building") != f.building:
			continue
		band = age_band(date_diff(today(), inv.due_date))
		row = by.setdefault((inv.customer, inv.unit), {"renter": inv.customer, "unit": inv.unit, "total": 0.0, **{f"b{i}": 0.0 for i in range(len(AGES))}})
		idx = [n for n, _lo, _hi in AGES].index(band)
		row[f"b{idx}"] = round(row[f"b{idx}"] + flt(inv.outstanding_amount), 2)
		row["total"] = round(row["total"] + flt(inv.outstanding_amount), 2)
	return columns, sorted(by.values(), key=lambda r: -r["total"])


# -- the calendar ----------------------------------------------------------------------------------------------------------------------------
def lease_calendar(f):
	columns = [_col("on", "Date", "Date", 110), _col("what", "What", "Data", 170), _col("unit", "Unit", "Link", 140, "Unit"), _col("renter", "Renter", "Data", 180), _col("status", "Status", "Data", 130), _col("record", "Record", "Data", 150)]
	rows, horizon = [], add_days(today(), 120)
	company = {"company": f.company} if f.get("company") else {}

	def keep(unit):
		return not f.get("building") or frappe.db.get_value("Unit", unit, "building") == f.building

	for l in frappe.get_all(leases.LEASE, filters={"status": ["in", leases.LIVE], "end_date": ["between", (today(), horizon)], **company}, fields=["name", "unit", "end_date", "status", "billing_customer"]):
		if keep(l.unit):
			rows.append({"on": l.end_date, "what": "Lease ends", "unit": l.unit, "renter": _renter_name(l.billing_customer), "status": l.status, "record": l.name})
	for q in frappe.get_all(quits.QUIT, filters={"status": ["in", quits.RUNNING], **company}, fields=["name", "unit", "quit_date", "status", "lease", "given_by"]):
		if keep(q.unit):
			rows.append({"on": q.quit_date, "what": f"Quit date ({q.given_by.lower()}'s notice)", "unit": q.unit, "renter": _renter_name(frappe.db.get_value(leases.LEASE, q.lease, "billing_customer")), "status": q.status, "record": q.name})
	for r in frappe.get_all(reviews.REVIEW, filters={"status": ["in", reviews.OPEN + (reviews.EFFECTIVE,)], "effective_date": [">=", today()], **company}, fields=["name", "unit", "effective_date", "status", "lease"]):
		if keep(r.unit):
			rows.append({"on": r.effective_date, "what": "New rent takes effect", "unit": r.unit, "renter": _renter_name(frappe.db.get_value(leases.LEASE, r.lease, "billing_customer")), "status": r.status, "record": r.name})
	for o in frappe.get_all("Renewal Offer", filters={"status": "Offered", **company}, fields=["name", "unit", "valid_until", "status", "lease"]):
		if keep(o.unit):
			rows.append({"on": o.valid_until, "what": "Renewal offer closes", "unit": o.unit, "renter": _renter_name(frappe.db.get_value(leases.LEASE, o.lease, "billing_customer")), "status": o.status, "record": o.name})
	rows.sort(key=lambda r: (getdate(r["on"]), r["what"]))
	return columns, rows


# -- occupancy rate and its monthly snapshot --------------------------------------------------------------------------------------------------
SNAPSHOT = "Occupancy Snapshot"
HELD = (occupancy.OCCUPIED, occupancy.NOTICE, occupancy.HOLDING)  # a unit with a renter in it (reserved units are not yet occupied)


def rate_now(company=None, building=None) -> dict:
	"""{building: (units, occupied)} for the lettable units that are not unavailable."""
	out = {}
	for u in _units(frappe._dict(company=company, building=building)):
		unit = frappe.get_doc("Unit", u.name)
		status = occupancy.status_of(unit)
		if status == occupancy.UNAVAILABLE:
			continue
		have, held = out.get(u.building, (0, 0))
		out[u.building] = (have + 1, held + (1 if status in HELD else 0))
	return out


def take_snapshot(company=None, day=None) -> int:
	"""On the last day of a month, one snapshot per building (idempotent). Returns how many were written."""
	day = getdate(day or today())
	if day != getdate(get_last_day(day)):
		return 0
	made = 0
	for building, (units, held) in rate_now(company).items():
		if frappe.db.exists(SNAPSHOT, {"building": building, "month_end": day}):
			continue
		frappe.get_doc({"doctype": SNAPSHOT, "company": frappe.db.get_value("Building", building, "company"), "building": building, "month_end": day, "units": units, "occupied": held,
		                "rate": round(100.0 * held / units, 1) if units else 0}).insert(ignore_permissions=True)
		made += 1
	return made


def occupancy_rate(f):
	columns = [_col("building", "Building", "Link", 180, "Building"), _col("period", "Period", "Data", 120), _col("units", "Lettable units", "Int", 110), _col("occupied", "Occupied", "Int", 100), _col("rate", "Occupancy rate %", "Percent", 130)]
	rows = [{"building": b, "period": "Today", "units": u, "occupied": o, "rate": round(100.0 * o / u, 1) if u else 0} for b, (u, o) in sorted(rate_now(f.get("company"), f.get("building")).items())]
	filters = {"company": f.company} if f.get("company") else {}
	if f.get("building"):
		filters["building"] = f.building
	for s in frappe.get_all(SNAPSHOT, filters=filters, fields=["building", "month_end", "units", "occupied", "rate"], order_by="month_end desc, building"):
		rows.append({"building": s.building, "period": f"Month end {s.month_end}", "units": s.units, "occupied": s.occupied, "rate": s.rate})
	if rows:
		company_total = {"building": "", "period": "Today, all buildings", "units": sum(r["units"] for r in rows if r["period"] == "Today"), "occupied": sum(r["occupied"] for r in rows if r["period"] == "Today")}
		company_total["rate"] = round(100.0 * company_total["occupied"] / company_total["units"], 1) if company_total["units"] else 0
		rows.insert(0, company_total)
	return columns, rows
