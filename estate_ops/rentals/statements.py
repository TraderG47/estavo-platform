"""Rent module R6c: the owner statement (rent spec 12): for one owner and a period, per building they own a share of: the rent invoiced, the rent received (paid online straight to their payee, or
collected by the estate offline), their share of it, what the office handed over, what the estate still holds for them, and the deposits recorded. The ESTAVO fee is not deducted yet (the rent fee
terms are not set), and the statement says so. Shares apply on the date of each invoice and payment, as in `held`. Read only."""
import frappe
from frappe import _
from frappe.utils import flt, fmt_money, formatdate, getdate, today

from estate_ops.payments.accounting import PAYSTACK_LIVE, PAYSTACK_TEST
from estate_ops.rentals import held, leases, owners


def _share(rows, day, owner) -> float:
	return sum(flt(o.share_percent) for o in owners.active_on(rows, getdate(day)) if o.owner_party == owner) / 100.0


def buildings_of(owner: str, start, end) -> list:
	"""The buildings the owner has a share in at any time in the period."""
	out = []
	for name in frappe.get_all("Building Owner", filters={"owner_party": owner, "parenttype": "Building"}, pluck="parent"):
		rows = [r for r in frappe.get_doc("Building", name).get("owners") if r.owner_party == owner]
		if any(getdate(r.start_date) <= getdate(end) and (not r.end_date or getdate(r.end_date) >= getdate(start)) for r in rows) and name not in out:
			out.append(name)
	return sorted(out)


def statement(owner: str, start, end) -> dict:
	"""{owner, period, buildings: [...], totals: {...}}. Every figure is the owner's share."""
	start, end = getdate(start), getdate(end)
	lines, total = [], dict.fromkeys(("invoiced", "received_online", "received_offline", "handed_over", "held"), 0.0)
	for building in buildings_of(owner, start, end):
		doc = frappe.get_doc("Building", building)
		company = doc.company
		inv = frappe.get_all("Sales Invoice", filters={"docstatus": 1, "charge_kind": "Rent", "company": company, "posting_date": ["between", (start, end)]}, fields=["grand_total", "posting_date", "unit"])
		invoiced = sum(flt(i.grand_total) * _share(doc.owners, i.posting_date, owner) for i in inv if frappe.db.get_value("Unit", i.unit, "building") == building)
		rec = frappe.db.sql(
			"""select pe.posting_date, r.allocated_amount, pe.mode_of_payment from `tabPayment Entry Reference` r
			join `tabPayment Entry` pe on pe.name = r.parent and pe.docstatus = 1 and pe.company = %(c)s and pe.posting_date between %(s)s and %(e)s
			join `tabSales Invoice` si on si.name = r.reference_name and si.docstatus = 1 and si.charge_kind = 'Rent'
			join `tabUnit` u on u.name = si.unit and u.building = %(b)s
			where r.reference_doctype = 'Sales Invoice'""", {"c": company, "s": start, "e": end, "b": building}, as_dict=True)
		online = sum(flt(r.allocated_amount) * _share(doc.owners, r.posting_date, owner) for r in rec if r.mode_of_payment in (PAYSTACK_LIVE, PAYSTACK_TEST))
		offline = sum(flt(r.allocated_amount) * _share(doc.owners, r.posting_date, owner) for r in rec if r.mode_of_payment not in (PAYSTACK_LIVE, PAYSTACK_TEST))
		handed = sum(flt(h.amount) for h in frappe.get_all(held.HANDOVER, filters={"building": building, "owner_party": owner, "handover_date": ["between", (start, end)]}, fields=["amount"]))
		still = next((r["held"] for r in held.held(company, building) if r["owner"] == owner), 0.0)
		deposits = sum(flt(l.deposit_amount) for l in frappe.get_all(leases.LEASE, filters={"status": ["in", leases.LIVE], "company": company, "deposit_amount": [">", 0]}, fields=["deposit_amount", "unit"])
		               if frappe.db.get_value("Unit", l.unit, "building") == building)
		lines.append({"building": building, "building_name": doc.get("building_name") or building, "invoiced": round(invoiced, 2), "received_online": round(online, 2), "received_offline": round(offline, 2),
		              "handed_over": round(handed, 2), "held": round(still, 2), "deposits": round(deposits, 2)})
		for k, v in (("invoiced", invoiced), ("received_online", online), ("received_offline", offline), ("handed_over", handed), ("held", still)):
			total[k] += v
	return {"owner": owner, "owner_name": frappe.db.get_value("Customer", owner, "customer_name") or owner, "start": str(start), "end": str(end), "buildings": lines,
	        "totals": {k: round(v, 2) for k, v in total.items()}, "fee_note": fee_note()}


def fee_note():
	"""Nothing to say about the ESTAVO fee until the client's rent fee terms are set (no "0, not deducted yet" shown to owners). Once they are: the fee is the estate's, charged to its licence
	credit, and is not deducted from the owner's share."""
	from estate_ops.licensing import units

	plan, terms = units.terms()
	if plan == "flow" and terms and terms.get("billing_basis") == "percent_of_rent" and float(terms.get("rent_fee_percent") or 0) > 0:
		return _("The ESTAVO fee ({0}% of rent) is paid by the estate from its licence credit. It is not deducted from your share.").format(terms["rent_fee_percent"])
	return ""


def statement_html(data: dict) -> str:
	e = frappe.utils.escape_html
	money = lambda v: fmt_money(v, currency="NGN")  # noqa: E731
	head = "<tr><th align='left'>Building</th><th>Rent invoiced</th><th>Paid online to your account</th><th>Collected by the estate</th><th>Handed over to you</th><th>Still held for you</th><th>Deposits recorded</th></tr>"
	rows = "".join(f"<tr><td>{e(b['building_name'])}</td>" + "".join(f"<td align='right'>{money(b[k])}</td>" for k in ("invoiced", "received_online", "received_offline", "handed_over", "held", "deposits")) + "</tr>" for b in data["buildings"])
	t = data["totals"]
	foot = f"<tr><td><b>Total</b></td>" + "".join(f"<td align='right'><b>{money(t[k])}</b></td>" for k in ("invoiced", "received_online", "received_offline", "handed_over", "held")) + "<td></td></tr>"
	return (f"<html><body style='font-family:sans-serif;font-size:12px'><h2>Owner statement</h2><p>{e(data['owner_name'])}<br>{formatdate(data['start'], 'd MMM yyyy')} to {formatdate(data['end'], 'd MMM yyyy')}</p>"
	        f"<p>Every figure is your share of the building's rent.</p><table width='100%' border='1' cellspacing='0' cellpadding='4'>{head}{rows}{foot}</table>"
	        f"{'<p>' + e(data['fee_note']) + '</p>' if data.get('fee_note') else ''}<p>Prepared {formatdate(today(), 'd MMM yyyy')}.</p></body></html>")


def my_customers(user: str | None = None) -> set:
	from estate_ops.portal import landlord, self_dealing

	mine = set()
	for contact in landlord.contacts_of_user(user or frappe.session.user):
		mine |= self_dealing.customers_of_contact(contact)
	return mine


def _check(owner: str):
	"""Staff open any owner's statement; an owner opens only their own (the guard against reading someone else's)."""
	if frappe.session.user == "Administrator" or set(frappe.get_roles()) & set(leases.STAFF + ("System Manager", "Finance Office", "Auditor")):
		return
	if owner not in my_customers():
		frappe.throw(_("You can open only your own statement."), frappe.PermissionError)


@frappe.whitelist()
def owner_statement(owner: str, start: str, end: str) -> dict:
	_check(owner)
	return statement(owner, start, end)


@frappe.whitelist()
def owner_statement_pdf(owner: str, start: str, end: str):
	from frappe.utils.pdf import get_pdf

	_check(owner)
	frappe.local.response.filename = "owner-statement.pdf"
	frappe.local.response.filecontent = get_pdf(statement_html(statement(owner, start, end)))
	frappe.local.response.type = "download"


# -- the renter's own view -------------------------------------------------------------------------------------------------------------------
def tenancies_of(user: str | None = None) -> list:
	"""The leases the signed-in person is a renter on: lease, unit, rent now, how often, next due, the end or quit date, the rent periods and any notice running. Nobody else's."""
	from estate_ops.rentals import quits, reviews, schedule

	mine = my_customers(user)
	if not mine:
		return []
	names = frappe.get_all("Lease Renter", filters={"customer": ["in", list(mine)], "parenttype": "Lease"}, pluck="parent")
	out = []
	for name in sorted(set(names)):
		lease = frappe.get_doc(leases.LEASE, name)
		if lease.status in (leases.DRAFT,):
			continue
		rows = schedule.rows_of(name)
		notice = frappe.db.get_value(quits.QUIT, {"lease": name, "status": ["in", quits.RUNNING]}, ["quit_date", "status", "given_by"], as_dict=True)
		out.append({"lease": name, "unit": frappe.db.get_value("Unit", lease.unit, "unit_name") or lease.unit, "status": lease.status, "rent": reviews.current_rent(lease), "frequency": lease.rent_frequency,
		            "starts": lease.start_date, "ends": lease.end_date, "next_due": next((r.due_date for r in rows if r.status in (schedule.SCHEDULED, schedule.INVOICED, schedule.PART, schedule.OVERDUE)), None),
		            "quit": notice, "periods": [{"from": r.period_start, "to": r.period_end, "due": r.due_date, "rent": r.rent_amount, "status": r.status} for r in rows if r.status != schedule.STOPPED]})
	return out
