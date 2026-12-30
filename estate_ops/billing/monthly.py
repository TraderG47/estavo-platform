"""The monthly invoice job (spec §8): scheduled, not ERPNext Subscription.

On the 1st, for every unit of an estate with billing enabled, raise that month's
invoices: due on the 1st of the following month, whole calendar month, never
pro-rated, and safe to re-run (one set per unit, billed party, kind and month).
Monthly estate dues and the access-code charge share one invoice; LAWMA has its own."""

import functools

import frappe

from estate_ops import services

from estate_ops.access import hold
from estate_ops.billing import arrival
from estate_ops.billing import credit as credit_mod
from frappe.utils import add_months, flt, get_first_day, getdate, now_datetime, today

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting, lawma_enabled
from estate_ops.utils import billing, lifecycle, ownership
from estate_ops.utils.address import unit_address

OCCUPANT, OWNER = billing.OCCUPANT, billing.OWNER


def _bulk_run(fn):
	"""Everything this produces is a bulk or automated send (spec 9a): held while the master switch is off."""

	@functools.wraps(fn)
	def inner(*args, **kwargs):
		from estate_ops.whatsapp import notify

		with notify.bulk():
			return fn(*args, **kwargs)

	return inner


def run_for_enabled_estates():
	"""Scheduled monthly (the 1st)."""
	for company in frappe.get_all("Company", pluck="name"):
		if int(get_setting(company, "billing_enabled") or 0):
			try:
				generate_monthly_invoices(company)
			except Exception:
				frappe.log_error(title="Monthly billing failed", message=company)


# One charge under two names (spec §8): an owner billed for the vacant unit is not billed dues for that month again.
SAME_CHARGE = ({"Monthly estate dues", "Vacant unit charge"},)


def already_billed(unit: str, month_start) -> set:
	"""The charges already billed for this unit and month, **whoever** was billed. Levies, fines and a hold's lift
	invoice are separate charges."""
	items = set(frappe.db.sql_list(
		"""select i.item_code from `tabSales Invoice` s join `tabSales Invoice Item` i on i.parent = s.name
		where s.unit = %s and s.billing_month = %s and s.docstatus < 2 and s.charge_kind in ('Estate', 'LAWMA')
		and ifnull(s.estate_access_hold, '') = ''""", (unit, month_start)))
	for group in SAME_CHARGE:
		if items & group:
			items |= group
	return items


def fee_lines(unit: dict, settings) -> list:
	"""[{item, charge_kind, amount, billed_party}] for one unit: estate defaults for its
	unit type, then the unit's own active Charge Settings. Zero-amount charges are skipped (never a ₦0 line),
	and LAWMA lines are skipped while LAWMA is switched off."""
	overrides = {r.fee: r for r in unit.get("charge_settings") or [] if r.active}
	lines = []
	lawma_on = lawma_enabled(unit.company)
	off = services.off_items(unit.company)  # charges of a switched-off service are never raised (spec 8.1)
	vacant = not unit.get("occupant") and not unit.get("is_short_let")  # a short-let unit counts as occupied (spec §8)
	for row in settings.default_charges:
		if row.unit_type != unit.unit_type:
			continue
		if row.item in off:
			continue
		if (row.charge_kind or "Estate") == "LAWMA" and not lawma_on:
			continue  # LAWMA is switched off: not billed, and not in any monthly total (pay ahead, covers you to, reminders)
		line = {"item": row.item, "charge_kind": row.charge_kind or "Estate", "amount": row.amount, "billed_party": row.billed_party or OCCUPANT}
		own = overrides.get(row.item)
		if own:
			if own.waive:
				continue
			if own.amount_override:
				line["amount"] = own.amount_override
			if own.billed_party:
				line["billed_party"] = own.billed_party
		if vacant:
			continue  # a vacant unit is billed only its own vacant charge (below), never the estate's recurring charges
		if line["amount"] and line["amount"] > 0:
			lines.append(line)
	if vacant:
		lines = vacant_lines(unit)
	# decision 45: where no owner is expected and none is recorded, there is no owner charge and nothing to report
	if (any(line["billed_party"] == OWNER for line in lines) and ownership.occupant_services_only(unit.building)
			and not any(ownership.effective_of(unit))):
		lines = [line for line in lines if line["billed_party"] != OWNER]
	return lines


VACANT_ITEM = "Vacant unit charge"


def vacant_lines(unit) -> list:
	"""The unit's own "Vacant charge to owner" while it has no Primary Resident (spec §8, decision 41): one line to the owner.
	Plots are charged like any other unit (user, 16 Dec 2026).
	No amount, or a building with no owner expected (occupant_services_only): nothing. Nothing else is billed to a vacant unit."""
	amount = flt(unit.get("vacant_charge"))
	if amount <= 0 or ownership.occupant_services_only(unit.building):
		return []
	return [{"item": VACANT_ITEM, "charge_kind": "Estate", "amount": amount, "billed_party": OWNER,
		"description": f"Vacant unit charge for {getdate(today()).strftime('%B %Y')} ({unit_address(unit.name)})"}]


def billable_this_month(unit, lines: list, month_start) -> tuple:
	"""(lines to bill, notes for the run's exceptions): arrival grace and access hold (move-in/out addendum §1, §4)."""
	notes = []
	if unit.occupant and arrival.is_arrival_month(unit.company, unit.occupant, month_start):
		kept = [line for line in lines if line["billed_party"] != OCCUPANT]
		if len(kept) != len(lines):
			notes.append("Arrival grace")
		lines = kept
	access = hold.access_items()
	if any(line["item"] in access for line in lines):
		held = lifecycle.is_enabled(unit.company, "stop_access_billing_on_hold") and hold.on_hold_on(unit.name, month_start)
		if held:
			notes.append("On access hold")
			hold.note_month_not_billed(held, month_start)
		if held or hold.lift_invoice_exists(unit.name, month_start):
			lines = [line for line in lines if line["item"] not in access]
	return lines, notes


@_bulk_run
def generate_monthly_invoices(company: str, month=None) -> dict:
	"""Raise the invoices for the calendar month containing `month` (default: this month)."""
	month_start = get_first_day(month or today())
	due = add_months(month_start, 1)
	settings = frappe.get_doc("Estate Settings", company)
	if frappe.db.exists("Unit", {"company": company, "vacant_charge": [">", 0]}):
		from estate_ops.billing import setup

		setup.ensure_vacant_item(company)
	created = existing = 0
	exceptions = []
	billed = set()
	for name in frappe.get_all("Unit", filters={"company": company}, pluck="name"):
		unit = frappe.get_doc("Unit", name)
		try:
			groups = {}
			lines, notes = billable_this_month(unit, fee_lines(unit, settings), month_start)
			exceptions += [f"{unit_address(unit.name)}: {note}" for note in notes]
			if not lines and not notes and not unit.get("occupant") and not unit.get("is_short_let"):
				exceptions.append(f"{unit_address(unit.name)}: vacant, not billed")
			done = already_billed(unit.name, month_start)
			existing += len({(line["billed_party"], line["charge_kind"]) for line in lines if line["item"] in done}
				- {(line["billed_party"], line["charge_kind"]) for line in lines if line["item"] not in done})
			for line in lines:
				if line["item"] in done:
					continue
				customer = billing.billed_customer(unit.name, line["billed_party"])
				if not customer:
					exceptions.append(f"{unit_address(unit.name)}: No billable owner" if line["item"] == VACANT_ITEM
						else f"{unit_address(unit.name)}: no {line['billed_party'].lower()} to bill for {line['item']}")
					continue
				if line["item"] == VACANT_ITEM:
					exceptions.append(f"{unit_address(unit.name)}: Vacant – billed to owner")
				groups.setdefault((customer, line["charge_kind"]), []).append(line)
			for (customer, kind), lines in groups.items():
				make_invoice(company, unit, customer, kind, lines, month_start, due)
				billed.add(customer)
				created += 1
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="Monthly billing: unit failed", message=f"{unit.name}\n{frappe.get_traceback()}")  # the cause, not only the unit: a missing fiscal year looked like a mystery on 31 Dec
			exceptions.append(f"{unit_address(unit.name)}: error (see Error Log)")
		else:
			frappe.db.commit()
	for customer in billed:  # advance payments settle the new bills automatically
		try:
			credit_mod.apply_credit(customer, company)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="Monthly billing: applying credit failed", message=customer)
	frappe.get_doc(
		{"doctype": "Billing Run", "company": company, "month": month_start, "invoices_created": created, "invoices_existing": existing,
		 "exceptions": "\n".join(sorted(set(exceptions))), "run_by": frappe.session.user}
	).insert(ignore_permissions=True)
	frappe.db.commit()
	return {"created": created, "existing": existing, "exceptions": sorted(set(exceptions))}


def make_invoice(company, unit, customer, kind, lines, month_start, due, label=None, posting_date=None, access_hold=None):
	label = label or getdate(month_start).strftime("%B %Y")
	invoice = frappe.get_doc(
		{
			"doctype": "Sales Invoice", "company": company, "customer": customer, "set_posting_time": 1,
			"posting_date": posting_date or month_start, "due_date": due, "estate_access_hold": access_hold, "unit": unit.name, "building": unit.building,
			"billing_month": month_start, "charge_kind": kind, "update_stock": 0, "ignore_pricing_rule": 1,
		}
	)
	for line in lines:
		invoice.append(
			"items",
			{"item_code": line["item"], "qty": 1, "rate": line["amount"], "description": line.get("description") or f"{line['item']} for {label} ({unit_address(unit.name)})"},
		)
	# ERPNext checks the *user's* read access to the receivable account when it fills in an
	# invoice. An Estate Administrator (levy, fines) does not have it, and the permission check
	# was already made by the caller, so build the invoice as the system user.
	user = frappe.session.user
	frappe.set_user("Administrator")
	try:
		invoice.flags.ignore_permissions = True
		invoice.insert()
		invoice.submit()
	finally:
		frappe.set_user(user)
	return invoice
