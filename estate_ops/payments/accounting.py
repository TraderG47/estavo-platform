"""Accounting for gateway money (design §7), set up per Company by configuration, not code paths:

* "Squad Clearing (Sandbox)" / "Squad Clearing": a Bank account per Company per gateway account (sandbox, live). Payment
  Entries go into it; Squad's next-day settlement is a transfer from clearing to the bank, matched
  in Bank Reconciliation. Sandbox and live money never share one.
* "Payment Gateway Charges" (expense): Squad's own fee, booked when the settlement is reconciled.
* "Payment Processing Fees Recovered" (income): the surcharge the payer adds on top.
* "VAT on Processing Fees" (liability): the VAT on that surcharge.
* Modes of Payment "Squad" and "Squad (Sandbox)".
Neither fee account ever reduces what a unit owes, and none touches LAWMA Fees Payable. Safe to re-run."""

import frappe

CHARGES = "Payment Gateway Charges"
RECOVERED = "Payment Processing Fees Recovered"
VAT = "VAT on Processing Fees"
MODE_LIVE, MODE_SANDBOX = "Squad", "Squad (Sandbox)"


def clearing_account_name(gateway_account: str, label: str | None = None, environment: str | None = None, company: str | None = None) -> str:
	"""Squad Clearing (Sandbox) for a sandbox account, Squad Clearing for a live one. Sandbox and live
	money never share a ledger. If another gateway account of the same environment already owns that
	ledger in this Company, this one is named after its label instead."""
	row = frappe.db.get_value("Estate Payment Gateway", gateway_account, ["account_name", "environment"], as_dict=True) if frappe.db.exists("Estate Payment Gateway", gateway_account) else None
	environment = environment or (row and row.environment) or "sandbox"
	label = label or (row and row.account_name) or gateway_account
	base = "Squad Clearing" if environment == "live" else "Squad Clearing (Sandbox)"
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


def ensure_for(company: str, gateway_account: str, environment: str | None = None, label: str | None = None) -> dict:
	"""Create (or find) every account this gateway account needs in `company`; returns them.
	Does not touch the gateway account's own Companies table (its controller does that)."""
	clearing = _ensure_account(company, clearing_account_name(gateway_account, label, environment, company), ["Bank Accounts"], "Asset", "Bank")
	accounts = {"clearing": clearing, **fee_accounts(company)}
	environment = environment or frappe.db.get_value("Estate Payment Gateway", gateway_account, "environment") or "sandbox"
	ensure_mode_of_payment(MODE_SANDBOX if environment == "sandbox" else MODE_LIVE, company, clearing)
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


def mode_of_payment(environment: str) -> str:
	return MODE_SANDBOX if environment == "sandbox" else MODE_LIVE
