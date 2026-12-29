"""Rent module R3b: rent invoices, and the state of each rent period (rent spec 6).

* **The daily job** raises ONE Sales Invoice for each Scheduled row whose due date minus the lease's lead days has arrived, to the lease's lead renter. It is idempotent: a row
  with an invoice is never invoiced again, a row is invoiced under a row lock, and a failure on one row never stops the rest. A row is invoiced only while its lease is live
  and rentals are switched on for the estate. Rent is in advance, so an invoice never covers more than one period (the 12-month advance limit is the yearly frequency).
* **The invoice** is for the rent only: no ESTAVO fee or VAT line ever appears on a renter's invoice (the licence credit's sweep takes the fee from the payee side, spec 8).
  It is booked to a LIABILITY account, "Rent Payable to Owners", not to the estate's income: rent is the owners' money, not the estate's.
* **Online payment is not in this release.** Rent goes to the building's payee, not to the estate's own account, so a rent invoice is kept out of the estate's pay screen and
  pay link (`payments/sessions.open_invoices`) until the payee routing is built (R3c). Staff record a rent received by cash or transfer as a Payment Entry as for any invoice.
* **The row follows its invoice** every day: Paid, Part paid, Overdue (unpaid after the due date plus the lease's grace days) or Invoiced; a cancelled invoice stops its row
  (it would otherwise be invoiced again at once)."""
import frappe
from frappe import _
from frappe.utils import add_days, flt, getdate, today

from estate_ops.rentals import leases, owners, schedule

RENT_ITEM, RENT_ACCOUNT, RENT_GROUP, KIND = "Rent", "Rent Payable to Owners", "Rent", "Rent"


def ensure_rent_item(company: str) -> str:
	"""The Rent Item and its liability account for this company; safe to re-run."""
	from estate_ops.billing import setup

	abbr = frappe.db.get_value("Company", company, "abbr")
	account = setup._ensure_liability_account(company, abbr, RENT_ACCOUNT)
	if not frappe.db.exists("Item Group", RENT_GROUP):
		frappe.get_doc({"doctype": "Item Group", "item_group_name": RENT_GROUP, "parent_item_group": "All Item Groups"}).insert(ignore_permissions=True)
	if not frappe.db.exists("Item", RENT_ITEM):
		frappe.get_doc({"doctype": "Item", "item_code": RENT_ITEM, "item_name": RENT_ITEM, "item_group": RENT_GROUP, "stock_uom": "Nos", "is_stock_item": 0,
		                "include_item_in_manufacturing": 0}).insert(ignore_permissions=True)
	item = frappe.get_doc("Item", RENT_ITEM)
	row = next((d for d in item.get("item_defaults") if d.company == company), None)
	if not row:
		item.append("item_defaults", {"company": company, "income_account": account})
		item.flags.ignore_permissions = True
		item.save()
	elif row.income_account != account:
		frappe.db.set_value("Item Default", row.name, "income_account", account)
	return account


def due_rows(day=None, company=None) -> list:
	"""Scheduled rows with no invoice whose lease is live and whose invoice date (due date less the lead days) has come."""
	day = getdate(day or today())
	out = []
	for row in frappe.db.sql(
			"""select r.name, r.lease, r.due_date, l.invoice_lead_days from `tabRent Schedule` r join `tabLease` l on l.name = r.lease
			where r.status = %s and ifnull(r.invoice, '') = '' and l.status in %s and (%s is null or r.company = %s) order by r.due_date, r.name""",
			(schedule.SCHEDULED, leases.LIVE, company, company), as_dict=True):
		if getdate(add_days(row.due_date, -int(row.invoice_lead_days or 0))) <= day:
			out.append(row.name)
	return out


def invoice_row(name: str):
	"""Raise the invoice for one row. Returns its name, or None when there is nothing to do (already invoiced, lease not live, rentals off)."""
	from estate_ops.billing import monthly

	row = frappe.db.get_value(schedule.ROW, name, ["name", "lease", "status", "invoice", "period_start", "period_end", "due_date", "rent_amount", "company", "unit"], as_dict=True, for_update=True)
	if not row or row.invoice or row.status != schedule.SCHEDULED:
		return None
	lease = frappe.get_doc("Lease", row.lease)
	if lease.status not in leases.LIVE or not owners.enabled(lease.company):
		return None
	ensure_rent_item(lease.company)
	unit = frappe.get_doc("Unit", lease.unit)
	label = _("Rent for {0} to {1}").format(frappe.utils.formatdate(row.period_start, "d MMM yyyy"), frappe.utils.formatdate(row.period_end, "d MMM yyyy"))
	invoice = monthly.make_invoice(lease.company, unit, lease.billing_customer, KIND, [{"item": RENT_ITEM, "amount": row.rent_amount, "description": f"{label} ({unit.name})"}],
		row.period_start, max(getdate(row.due_date), getdate(today())), label=label, posting_date=getdate(today()))
	frappe.db.set_value("Sales Invoice", invoice.name, "rent_schedule", row.name)
	frappe.db.set_value(schedule.ROW, row.name, {"status": schedule.INVOICED, "invoice": invoice.name})
	return invoice.name


def tell_renter(lease_name: str, invoice_name: str):
	"""A plain e-mail that the invoice is raised (no pay link yet: online rent payment is R3c). Failure to send never undoes the invoice."""
	try:
		lease = frappe.get_doc("Lease", lease_name)
		email = frappe.db.get_value("Customer", lease.billing_customer, "email_id")
		if not email:
			return
		inv = frappe.db.get_value("Sales Invoice", invoice_name, ["grand_total", "due_date"], as_dict=True)
		unit = frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit
		frappe.sendmail(recipients=[email], subject=_("Your rent invoice for {0}").format(unit),
			message=_("<p>A rent invoice {0} of {1} for {2} is ready. It is due on {3}. You can see it in your portal; ask the estate office how to pay.</p>").format(
				invoice_name, frappe.utils.fmt_money(inv.grand_total, currency="NGN"), frappe.utils.escape_html(unit), frappe.utils.formatdate(inv.due_date, "d MMM yyyy")))
	except Exception:
		frappe.log_error(title="Rent invoice e-mail was not sent", message=invoice_name)


def sync_status(day=None, company=None) -> int:
	"""Bring each invoiced row's status in line with its invoice. Returns how many rows changed."""
	day, changed = getdate(day or today()), 0
	for row in frappe.get_all(schedule.ROW, filters={"invoice": ["is", "set"], "status": ["in", (schedule.INVOICED, schedule.PART, schedule.OVERDUE, schedule.PAID)], **({"company": company} if company else {})},
	                          fields=["name", "lease", "invoice", "due_date", "status"]):
		inv = frappe.db.get_value("Sales Invoice", row.invoice, ["docstatus", "outstanding_amount", "grand_total"], as_dict=True)
		if not inv:
			continue
		grace = int(frappe.db.get_value("Lease", row.lease, "grace_days") or 0)
		if inv.docstatus == 2:
			new = schedule.STOPPED
		elif flt(inv.outstanding_amount) <= 0:
			new = schedule.PAID
		elif getdate(add_days(row.due_date, grace)) < day:
			new = schedule.OVERDUE
		elif flt(inv.outstanding_amount) < flt(inv.grand_total):
			new = schedule.PART
		else:
			new = schedule.INVOICED
		if new != row.status:
			frappe.db.set_value(schedule.ROW, row.name, "status", new)
			changed += 1
	return changed


def daily(company=None):
	"""Invoice the rows that are due, then bring every row's status up to date. Scheduled work goes on whatever the licence. (`company` narrows it, for tests.)"""
	for name in due_rows(company=company):
		try:
			frappe.db.savepoint("rent_invoice")
			invoice = invoice_row(name)
			if invoice:
				frappe.db.commit()
				tell_renter(frappe.db.get_value(schedule.ROW, name, "lease"), invoice)
		except Exception:
			frappe.db.rollback(save_point="rent_invoice")
			frappe.log_error(title="Rent invoice failed", message=name)
	sync_status(company=company)
