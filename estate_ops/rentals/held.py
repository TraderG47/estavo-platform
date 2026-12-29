"""Rent held for owners (Q66): rent paid offline (cash or deposit) sits with the estate until the Finance Office hands it to the owner.

Collected: every submitted Payment Entry that settles a rent invoice (Sales Invoice charge kind "Rent", late fees included) by a mode other than Paystack,
split between the building's owners by their shares on the payment date. Handed over: the Rent Handover records (a reversal is a record of its own, negative).
Held = collected - handed over. A handover posts Dr "Rent Payable to Owners" / Cr the cash or bank account of the mode of payment, so the liability falls with it.
Online rent never appears here: it goes straight to the building's payee."""
import frappe
from frappe import _
from frappe.utils import flt, getdate, today

from estate_ops.payments.accounting import PAYSTACK_LIVE, PAYSTACK_TEST
from estate_ops.rentals import invoicing, owners

HANDOVER = "Rent Handover"
FINANCE = ("Finance Office", "System Manager")
READ = FINANCE + ("Estate President", "Estate Administrator", "Estate Office", "Auditor")


def collected(company: str, building: str | None = None, upto=None) -> dict:
	"""{(building, owner): amount} collected offline for the owners."""
	rows = frappe.db.sql(
		"""select pe.posting_date, r.allocated_amount, u.building from `tabPayment Entry Reference` r
		join `tabPayment Entry` pe on pe.name = r.parent and pe.docstatus = 1 and pe.company = %(c)s and ifnull(pe.mode_of_payment, '') not in (%(l)s, %(t)s)
		join `tabSales Invoice` si on si.name = r.reference_name and si.docstatus = 1 and si.charge_kind = 'Rent'
		join `tabUnit` u on u.name = si.unit
		where r.reference_doctype = 'Sales Invoice' and (%(b)s is null or u.building = %(b)s) and (%(d)s is null or pe.posting_date <= %(d)s)""",
		{"c": company, "l": PAYSTACK_LIVE, "t": PAYSTACK_TEST, "b": building, "d": getdate(upto) if upto else None}, as_dict=True)
	out, cache = {}, {}
	for r in rows:
		if r.building not in cache:
			cache[r.building] = frappe.get_doc("Building", r.building).get("owners") or []
		day = getdate(r.posting_date)
		for o in owners.active_on(cache[r.building], day):
			key = (r.building, o.owner_party)
			out[key] = out.get(key, 0) + flt(r.allocated_amount) * flt(o.share_percent) / 100
	return out


def handed_over(company: str, building: str | None = None) -> dict:
	out = {}
	for h in frappe.get_all(HANDOVER, filters={"company": company, **({"building": building} if building else {})}, fields=["building", "owner_party", "amount"]):
		out[(h.building, h.owner_party)] = out.get((h.building, h.owner_party), 0) + flt(h.amount)
	return out


def held(company: str, building: str | None = None) -> list:
	"""[{building, owner, collected, handed_over, held}] sorted by owner then building, rounded to the kobo."""
	got, gave = collected(company, building), handed_over(company, building)
	rows = []
	for key in sorted(set(got) | set(gave), key=lambda k: (k[1], k[0])):
		c, g = round(got.get(key, 0), 2), round(gave.get(key, 0), 2)
		rows.append({"building": key[0], "owner": key[1], "collected": c, "handed_over": g, "held": round(c - g, 2)})
	return rows


def held_for(company: str, building: str, owner: str) -> float:
	return next((r["held"] for r in held(company, building) if r["owner"] == owner), 0.0)


def check_new(doc):
	if doc.reverses:
		return
	if flt(doc.amount) <= 0:
		frappe.throw(_("The amount handed over must be above zero."))
	if getdate(doc.handover_date) > getdate(today()):
		frappe.throw(_("A handover cannot be dated in the future."))
	if flt(doc.amount) > held_for(doc.company, doc.building, doc.owner_party) + 0.005:
		frappe.throw(_("Only {0} is held for this owner in this building: a handover cannot be more than what is held.").format(held_for(doc.company, doc.building, doc.owner_party)))


def _cash_account(company: str, mode: str) -> str:
	account = frappe.db.get_value("Mode of Payment Account", {"parent": mode, "company": company}, "default_account")
	if not account:
		frappe.throw(_("The mode of payment {0} has no account for this company: set it up first.").format(mode))
	return account


def post_journal(doc):
	amount = flt(doc.amount)
	liability = invoicing.ensure_rent_item(doc.company)
	cash = _cash_account(doc.company, doc.mode_of_payment)
	lines = [{"account": liability, "debit_in_account_currency": amount}, {"account": cash, "credit_in_account_currency": amount}]
	if amount < 0:  # a reversal puts the money back where it came from
		lines = [{"account": cash, "debit_in_account_currency": -amount}, {"account": liability, "credit_in_account_currency": -amount}]
	je = frappe.get_doc({"doctype": "Journal Entry", "voucher_type": "Bank Entry", "company": doc.company, "posting_date": doc.handover_date, "cheque_no": doc.name,
	                     "cheque_date": doc.handover_date, "user_remark": f"Rent handed over to the owner {doc.owner_party} ({doc.building}): {doc.name}", "accounts": lines})
	je.flags.ignore_permissions = True
	je.insert()
	je.submit()
	frappe.db.set_value(HANDOVER, doc.name, "journal_entry", je.name, update_modified=False)


@frappe.whitelist()
def record_handover(company: str, building: str, owner_party: str, amount: float, mode_of_payment: str, handover_date: str | None = None, reference: str = "", note: str = "") -> str:
	frappe.only_for(FINANCE)
	doc = frappe.get_doc({"doctype": HANDOVER, "company": company, "building": building, "owner_party": owner_party, "amount": flt(amount), "mode_of_payment": mode_of_payment,
	                      "handover_date": handover_date or today(), "reference": reference, "note": note})
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc.name


@frappe.whitelist()
def reverse_handover(name: str, note: str = "") -> str:
	"""Undo a handover recorded in error: a new record of the same amount, negative, linked to it. A handover is reversed once."""
	frappe.only_for(FINANCE)
	orig = frappe.get_doc(HANDOVER, name)
	if flt(orig.amount) <= 0 or frappe.db.exists(HANDOVER, {"reverses": name}):
		frappe.throw(_("This handover is already reversed, or is itself a reversal."))
	doc = frappe.get_doc({"doctype": HANDOVER, "company": orig.company, "building": orig.building, "owner_party": orig.owner_party, "amount": -flt(orig.amount),
	                      "mode_of_payment": orig.mode_of_payment, "handover_date": today(), "reverses": name, "note": note or _("Reversal of {0}").format(name)})
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc.name
