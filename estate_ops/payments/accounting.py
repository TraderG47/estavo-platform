"""Accounting for gateway money (spec 6), set up per Company by configuration, not code paths:

* "Paystack Clearing (Test)" / "Paystack Clearing": the estate's Paystack settlement account, a Bank account per Company
  (test, live). Payment Entries record the full receipt into it; Paystack's fee and any Flexsource share are taken out of
  it as they are known (from fees_split), so its balance is what Paystack settles to the estate's subaccount at T+1,
  matched in Bank Reconciliation. Test and live money never share one.
* "Payment Gateway Charges" (expense): Paystack's fee where the subaccount bore it.
* "ESTAVO Technology Service Fee" (expense): Flexsource's share of a payment, when there is one (resident-paid, 3a).
* "Payment Processing Fees Recovered" (income): the surcharge the payer adds on top.
* "VAT on Processing Fees" (liability): the VAT on that surcharge.
* Modes of Payment "Paystack" and "Paystack (Test)".
Neither fee account ever reduces what a unit owes, and none touches LAWMA Fees Payable. Safe to re-run."""

import frappe

CHARGES = "Payment Gateway Charges"
RECOVERED = "Payment Processing Fees Recovered"
VAT = "VAT on Processing Fees"
TECH_FEE = "ESTAVO Technology Service Fee"
PAYSTACK_LIVE, PAYSTACK_TEST = "Paystack", "Paystack (Test)"


def clearing_account_name(gateway_account: str, label: str | None = None, environment: str | None = None, company: str | None = None, provider: str | None = None) -> str:
	"""Paystack Clearing (Test) for a test account, Paystack Clearing for a live one. If another gateway account of the same
	environment already owns that ledger in this Company, this one is named after its label instead."""
	row = frappe.db.get_value("Estate Payment Gateway", gateway_account, ["account_name", "environment", "provider"], as_dict=True) if frappe.db.exists("Estate Payment Gateway", gateway_account) else None
	environment = environment or (row and row.environment) or "sandbox"
	label = label or (row and row.account_name) or gateway_account
	base = "Paystack Clearing" if environment == "live" else "Paystack Clearing (Test)"
	if company:
		abbr = frappe.db.get_value("Company", company, "abbr")
		owner = frappe.db.get_value("Estate Payment Gateway Company", {"clearing_account": f"{base} - {abbr}", "parenttype": "Estate Payment Gateway"}, "parent")
		if owner and owner != gateway_account:
			return f"{base} ({label})"
	return base


def _group(company, names, root_type):
	for name in names:
		found = frappe.db.get_value("Account", {"company": company, "account_name": name, "is_group": 1}, "name")
		if found:
			return found
	return frappe.db.get_value("Account", {"company": company, "root_type": root_type, "is_group": 1, "parent_account": ["is", "set"]}, "name") or frappe.db.get_value(
		"Account", {"company": company, "root_type": root_type, "is_group": 1}, "name"
	)


def _ensure_account(company, name, parent_names, root_type, account_type=""):
	abbr = frappe.db.get_value("Company", company, "abbr")
	full = f"{name} - {abbr}"
	if frappe.db.exists("Account", full):
		return full
	parent = _group(company, parent_names, root_type)
	if not parent:
		frappe.throw(f"{company} has no account group to put {name} under.")
	return frappe.get_doc(
		{"doctype": "Account", "account_name": name, "company": company, "parent_account": parent, "is_group": 0, "account_type": account_type, "root_type": root_type}
	).insert(ignore_permissions=True).name


def fee_accounts(company) -> dict:
	return {
		"charges": _ensure_account(company, CHARGES, ["Indirect Expenses", "Expenses"], "Expense"),
		"recovered": _ensure_account(company, RECOVERED, ["Indirect Income", "Income"], "Income"),
		"vat": _ensure_account(company, VAT, ["Duties and Taxes", "Current Liabilities"], "Liability"),
	}


def ensure_mode_of_payment(name: str, company: str, account: str):
	if not frappe.db.exists("Mode of Payment", name):
		frappe.get_doc({"doctype": "Mode of Payment", "mode_of_payment": name, "type": "Bank", "enabled": 1}).insert(ignore_permissions=True)
	mode = frappe.get_doc("Mode of Payment", name)
	if not any(r.company == company for r in mode.accounts):
		mode.append("accounts", {"company": company, "default_account": account})
		mode.flags.ignore_permissions = True
		mode.save()


def ensure_for(company: str, gateway_account: str, environment: str | None = None, label: str | None = None, provider: str | None = None) -> dict:
	"""Create (or find) every account this gateway account needs in `company`; returns them.
	Does not touch the gateway account's own Companies table (its controller does that)."""
	provider = provider or frappe.db.get_value("Estate Payment Gateway", gateway_account, "provider") or "Paystack"
	clearing = _ensure_account(company, clearing_account_name(gateway_account, label, environment, company, provider), ["Bank Accounts"], "Asset", "Bank")
	accounts = {"clearing": clearing, **fee_accounts(company)}
	environment = environment or frappe.db.get_value("Estate Payment Gateway", gateway_account, "environment") or "sandbox"
	ensure_mode_of_payment(mode_of_payment(environment, provider), company, clearing)
	return accounts


def attach_company(gateway_account: str, company: str) -> None:
	"""Make sure the gateway account lists this Company (and its clearing account)."""
	doc = frappe.get_doc("Estate Payment Gateway", gateway_account)
	if any(r.company == company for r in doc.companies):
		return
	doc.append("companies", {"company": company})
	doc.flags.ignore_permissions = True
	doc.save()


def clearing_account(gateway_account: str, company: str) -> str:
	found = frappe.db.get_value("Estate Payment Gateway Company", {"parent": gateway_account, "company": company}, "clearing_account")
	return found or ensure_for(company, gateway_account)["clearing"]


def mode_of_payment(environment: str, provider: str = "Paystack") -> str:
	return PAYSTACK_TEST if environment == "sandbox" else PAYSTACK_LIVE


RENT_PURPOSES = ("rent", "rent_part")


def book_rent_to_owner(txn, payment_entry: str | None = None) -> str | None:
	"""A rent payment goes straight to the building's payee (Paystack settles to the payee's subaccount), so the estate's books never receive it: the Payment Entry
	recorded the receipt into the clearing account and settled the renter's invoice, and this entry moves it on, Dr "Rent Payable to Owners" (the liability the rent invoice
	created) and Cr the clearing account, once per session. The clearing account then holds none of it and the liability to the owners is discharged. Paystack's fee on a rent
	payment is the payee's (the split bears it on the subaccount) and Flexsource's sweep share is the client's licence-credit business, so neither is booked here."""
	from estate_ops.rentals import invoicing

	remark = f"Rent paid directly to the owners' payee: {txn.our_ref}"
	if frappe.db.exists("Journal Entry", {"cheque_no": txn.our_ref, "user_remark": remark, "docstatus": ["!=", 2]}):
		return None
	amount = frappe.utils.flt(txn.net_amount)
	if amount <= 0:
		return None
	liability = invoicing.ensure_rent_item(txn.company)
	je = frappe.get_doc({
		"doctype": "Journal Entry", "voucher_type": "Bank Entry", "company": txn.company, "posting_date": frappe.utils.today(), "cheque_no": txn.our_ref,
		"cheque_date": frappe.utils.today(), "user_remark": remark,
		"accounts": [{"account": liability, "debit_in_account_currency": amount}, {"account": clearing_account(txn.gateway_account, txn.company), "credit_in_account_currency": amount}]})
	je.flags.ignore_permissions = True
	je.insert()
	je.submit()
	return je.name


def book_shares(txn_name: str) -> str | None:
	"""Paystack's fee (and Flexsource's share, if any) out of the settlement account, once per session, when both the
	Payment Entry and the shares are known. Returns the Journal Entry."""
	txn = frappe.get_doc("Gateway Transaction", txn_name)
	if txn.purpose in RENT_PURPOSES:
		return None  # see book_rent_to_owner
	fee, flex = frappe.utils.flt(txn.get("paystack_fee")), frappe.utils.flt(txn.get("flexsource_fee"))
	if txn.get("fees_journal") or not txn.payment_entry or (fee <= 0 and flex <= 0):
		return txn.get("fees_journal")
	clearing = clearing_account(txn.gateway_account, txn.company)
	accounts = []
	if fee > 0:
		accounts.append({"account": fee_accounts(txn.company)["charges"], "debit_in_account_currency": fee})
	if flex > 0:
		accounts.append({"account": _ensure_account(txn.company, TECH_FEE, ["Indirect Expenses", "Expenses"], "Expense"), "debit_in_account_currency": flex})
	accounts.append({"account": clearing, "credit_in_account_currency": fee + flex})
	je = frappe.get_doc({
		"doctype": "Journal Entry", "voucher_type": "Bank Entry", "company": txn.company, "posting_date": frappe.utils.today(),
		"cheque_no": txn.our_ref, "cheque_date": frappe.utils.today(), "accounts": accounts,
		"user_remark": f"Paystack fee{' and Flexsource share' if flex > 0 else ''} on {txn.our_ref} (from Paystack's fees_split)",
	})
	je.flags.ignore_permissions = True
	je.insert()
	je.submit()
	frappe.db.set_value("Gateway Transaction", txn.name, "fees_journal", je.name, update_modified=False)
	return je.name
