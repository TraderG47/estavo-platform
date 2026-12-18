"""The Technology Service Fee (spec 9.3): resident-paid estates, on the split path built in phase 3.

* The terms are in the signed licence (method `resident`, `fee`: a percentage of the estate contribution or a fixed sum
  per invoice, and the days after due before an unpaid fee restricts the resident). No estate user can change them.
* Every invoice for estate services gets one "Technology Service Fee" line. A percentage is worked on the charges that
  count toward it (Item `estavo_fee_basis`); pass-through charges (the garbage collection fee) never count, and a
  garbage-collection-only invoice has no fee. The line credits "Technology Service Fee Payable - Flexsource".
* Part-payments settle the fee first, per invoice: the fee settled is min(fee, amount paid on that invoice).
* A gateway payment sends the fee it settles as Paystack's `transaction_charge` (bearer: subaccount); Paystack's
  `fees_split` then clears the payable (payments.accounting.book_shares). A payment outside the gateway leaves the fee
  owed by the estate to Flexsource, on the monthly statement (report "Technology Service Fee Statement").
* A fee still outstanding `unpaid_days` after its invoice's due date takes away portal self-service and notices from
  that resident, never access codes; paying it restores both at once.
"""

import frappe
from frappe.utils import add_days, flt, today

ITEM = "Technology Service Fee"
PAYABLE = "Technology Service Fee Payable - Flexsource"
ITEM_GROUP = "Platform Fees"
NO_FEE_KINDS = ("LAWMA",)  # pass-through only
GATEWAY_MODES = ("Paystack", "Paystack (Test)")
UNPAID = "Technology Service Fee unpaid"
# Notices that are part of using access codes, which an unpaid fee never withdraws.
KEPT_NOTICES = ("visitor_pass_used", "visitor_pass_checkin")


# --- terms ----------------------------------------------------------------------------------------------------------

def terms() -> dict | None:
	"""The fee terms of this site's licence, or None (company-paid, or no valid licence)."""
	from estate_ops.licensing import api

	st = api.state()
	return st.fee if st.valid and st.method == "resident" and st.fee else None


def active() -> bool:
	return terms() is not None


# --- set-up ---------------------------------------------------------------------------------------------------------

def payable_account(company: str) -> str:
	from estate_ops.payments.accounting import _ensure_account

	return _ensure_account(company, PAYABLE, ["Duties and Taxes", "Current Liabilities"], "Liability")


def ensure_setup(company: str) -> str:
	"""The payable account and the fee Item for this Company (idempotent). Returns the account."""
	account = payable_account(company)
	if not frappe.db.exists("Item Group", ITEM_GROUP):
		frappe.get_doc({"doctype": "Item Group", "item_group_name": ITEM_GROUP, "parent_item_group": "All Item Groups"}).insert(ignore_permissions=True)
	if not frappe.db.exists("Item", ITEM):
		item = frappe.get_doc({"doctype": "Item", "item_code": ITEM, "item_name": ITEM, "item_group": ITEM_GROUP, "stock_uom": "Nos",
			"is_stock_item": 0, "include_item_in_manufacturing": 0, "estavo_fee_basis": 0})
		item.append("item_defaults", {"company": company, "income_account": account})
		item.insert(ignore_permissions=True)
	elif not frappe.db.exists("Item Default", {"parent": ITEM, "company": company}):
		item = frappe.get_doc("Item", ITEM)
		item.append("item_defaults", {"company": company, "income_account": account})
		item.flags.ignore_permissions = True
		item.save()
	for name in pass_through_items():
		if frappe.db.get_value("Item", name, "estavo_fee_basis"):
			frappe.db.set_value("Item", name, "estavo_fee_basis", 0, update_modified=False)
	return account


def pass_through_items() -> tuple:
	from estate_ops.services import SERVICES

	return tuple(i for i in SERVICES["garbage_collection"].get("items", ()) if frappe.db.exists("Item", i))


# --- the invoice line -----------------------------------------------------------------------------------------------

def counts(item_code: str) -> bool:
	if item_code == ITEM or item_code in pass_through_items():
		return False
	value = frappe.db.get_value("Item", item_code, "estavo_fee_basis")
	return bool(int(value)) if value is not None else True


def fee_for(doc, fee_terms: dict) -> float:
	"""The fee this invoice carries under `fee_terms` (naira, 2 decimals)."""
	if doc.get("is_return") or (doc.get("charge_kind") or "Estate") in NO_FEE_KINDS:
		return 0.0
	lines = [i for i in doc.get("items") or [] if i.item_code != ITEM]
	basis = sum(flt(i.amount) for i in lines if counts(i.item_code))
	if basis <= 0:
		return 0.0
	if fee_terms["basis"] == "percent":
		return flt(basis * flt(fee_terms["value"]) / 100, 2)
	return flt(int(fee_terms["value"]) / 100, 2)


def sales_invoice_before_validate(doc, method=None):
	"""Sales Invoice before_validate: put the fee line on a draft invoice of a resident-paid estate (one line, kept in
	step with the charges), so ERPNext's totals include it."""
	if doc.docstatus != 0:
		return
	fee_terms = terms()
	if not fee_terms:
		return
	fee = fee_for(doc, fee_terms)
	doc.items = [i for i in doc.items if i.item_code != ITEM]
	doc.estavo_tech_fee = fee
	if fee <= 0:
		return
	account = ensure_setup(doc.company)
	doc.append("items", {"item_code": ITEM, "item_name": ITEM, "description": ITEM, "qty": 1, "rate": fee, "amount": fee,
		"income_account": account, "uom": "Nos", "conversion_factor": 1})


# --- fee-first settlement ------------------------------------------------------------------------------------------

def fee_of(invoice: str) -> float:
	return flt(frappe.db.get_value("Sales Invoice", invoice, "estavo_tech_fee"))


def settled(invoice: str) -> float:
	"""The fee settled on this invoice so far: payments settle the fee first."""
	row = frappe.db.get_value("Sales Invoice", invoice, ["estavo_tech_fee", "grand_total", "outstanding_amount"], as_dict=True)
	if not row or not flt(row.estavo_tech_fee):
		return 0.0
	paid = max(0.0, flt(row.grand_total) - flt(row.outstanding_amount))
	return min(flt(row.estavo_tech_fee), paid)


def outstanding_fee(invoice: str) -> float:
	return max(0.0, fee_of(invoice) - settled(invoice))


def fee_in_allocation(allocation: list) -> float:
	"""The fee a payment allocated as [{invoice, amount}] settles: on each invoice, the fee still outstanding first."""
	total = 0.0
	for row in allocation or []:
		invoice = row.get("invoice")
		if invoice and frappe.db.exists("Sales Invoice", invoice):
			total += min(flt(row.get("amount")), outstanding_fee(invoice))
	return flt(total, 2)


def fee_by_payment(invoice: str) -> list:
	"""[{payment_entry, posting_date, fee, gateway}] in payment order: which payment settled how much of the fee."""
	fee = fee_of(invoice)
	if fee <= 0:
		return []
	rows = frappe.db.sql("""select pe.name, pe.posting_date, pe.mode_of_payment, ref.allocated_amount
		from `tabPayment Entry Reference` ref join `tabPayment Entry` pe on pe.name = ref.parent
		where ref.reference_doctype = 'Sales Invoice' and ref.reference_name = %s and pe.docstatus = 1
		order by pe.posting_date, pe.creation""", invoice, as_dict=True)
	left, out = fee, []
	for r in rows:
		part = min(left, flt(r.allocated_amount))
		if part > 0:
			out.append({"payment_entry": r.name, "posting_date": r.posting_date, "fee": flt(part, 2), "gateway": r.mode_of_payment in GATEWAY_MODES})
			left -= part
		if left <= 0:
			break
	return out


# --- unpaid fee ----------------------------------------------------------------------------------------------------

def overdue_invoices(customer: str) -> list:
	fee_terms = terms()
	if not fee_terms or not customer:
		return []
	cutoff = add_days(today(), -int(fee_terms.get("unpaid_days") or 14))
	rows = frappe.get_all("Sales Invoice", filters={"customer": customer, "docstatus": 1, "estavo_tech_fee": [">", 0],
		"outstanding_amount": [">", 0], "due_date": ["<", cutoff]}, pluck="name")
	return [r for r in rows if outstanding_fee(r) > 0]


def restricted(customer: str) -> bool:
	return bool(overdue_invoices(customer))


def contact_restricted(contact: str) -> bool:
	"""A resident whose account (any Customer linked to the contact) has an overdue fee."""
	if not contact or not active():
		return False
	customers = frappe.get_all("Dynamic Link", filters={"parenttype": "Contact", "parent": contact, "link_doctype": "Customer"},
		pluck="link_name")
	return any(restricted(c) for c in customers)


# Portal pages and calls a restricted resident keeps: paying, their bills and receipts, and access codes (never withdrawn).
KEPT_PATHS = ("/my-estate/pay", "/my-estate/paylink", "/my-estate/invoice", "/my-estate/receipt", "/my-estate/statement",
	"/my-estate/access-codes", "/login", "/api/method/login", "/api/method/logout")
KEPT_METHODS = ("estate_ops.payments.", "estate_ops.access.", "estate_ops.portal.actions.codes_report_pdf", "frappe.")


def before_request():
	"""Portal self-service stops for a resident with an overdue fee: they are sent to the pay page; paying, their bills
	and access codes stay."""
	request = getattr(frappe.local, "request", None)
	if not request or frappe.session.user in (None, "Guest") or not active():
		return
	path = request.path or ""
	if not (path.startswith("/my-estate") or path.startswith("/api/method/estate_ops.portal")):
		return
	if path == "/my-estate" or path.startswith(KEPT_PATHS):
		return
	if path.startswith("/api/method/"):
		method = path[len("/api/method/"):]
		if method.startswith(KEPT_METHODS):
			return
	if frappe.get_cached_value("User", frappe.session.user, "user_type") != "Website User":
		return
	contact = frappe.db.get_value("Contact", {"user": frappe.session.user}, "name")
	if not contact_restricted(contact):
		return
	if path.startswith("/api/"):
		frappe.throw("Self-service is paused until the Technology Service Fee on your account is paid.", frappe.PermissionError)
	frappe.local.flags.redirect_location = "/my-estate/pay?fee=unpaid"
	raise frappe.Redirect
