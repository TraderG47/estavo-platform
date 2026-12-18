"""One-off billing configuration for an estate (spec §8): the LAWMA liability account,
the fee Items and the seeded default charges. Safe to re-run. Does not switch billing on."""

import frappe

from estate_ops.billing import transfers

LAWMA_ACCOUNT = "LAWMA Fees Payable"
ACCESS_CODE_ACCOUNT = "Access-code Fees Payable to Flexsource"
ACCESS_CODE_ITEM = "Access Code Service"
DUES_ITEM = "Monthly estate dues"  # the monthly dues charge: always this name, never "Estate dues" or "security dues"
OLD_DUES_ITEM = "Estate Dues"
DUES_DESCRIPTION = "Monthly estate dues"
ITEMS = {  # item -> (charge_kind, group)
	DUES_ITEM: ("Estate", "Recurring Dues"),
	"LAWMA Fee": ("LAWMA", "Recurring Dues"),
	"Access Code Service": ("Estate", "Recurring Dues"),
	"Fine": ("Estate", "Fines"),
	"Vacant unit charge": ("Estate", "Recurring Dues"),  # the owner's charge while a unit has no Primary Resident (spec §8)
}
# The starter schedule a new estate begins with (item, unit_type) -> amount; the estate sets its own at onboarding.
DEFAULTS = {
	(DUES_ITEM, "Standalone"): 15000, (DUES_ITEM, "Terrace unit"): 15000, (DUES_ITEM, "Flat"): 10000,
	("LAWMA Fee", "Standalone"): 7000, ("LAWMA Fee", "Terrace unit"): 7000, ("LAWMA Fee", "Flat"): 7000,
	("Access Code Service", "Standalone"): 1000, ("Access Code Service", "Terrace unit"): 1000, ("Access Code Service", "Flat"): 1000,
}


@frappe.whitelist()
def setup_billing(company: str):
	if not ({"Estate Administrator", "System Manager"} & set(frappe.get_roles())):
		frappe.throw("Not permitted", frappe.PermissionError)
	abbr = frappe.db.get_value("Company", company, "abbr")
	lawma = ensure_lawma_account(company, abbr)
	transfers.ensure_refunds_account(company)
	for group in ("Recurring Dues", "Levies", "Fines"):
		if not frappe.db.exists("Item Group", group):
			frappe.get_doc({"doctype": "Item Group", "item_group_name": group, "parent_item_group": "All Item Groups"}).insert(ignore_permissions=True)
	ensure_items(company, lawma)
	if not frappe.db.exists("Estate Settings", company):
		frappe.get_doc({"doctype": "Estate Settings", "company": company}).insert(ignore_permissions=True)
	settings = frappe.get_doc("Estate Settings", company)
	if not settings.default_charges:
		for (item, unit_type), amount in DEFAULTS.items():
			settings.append("default_charges", {"item": item, "charge_kind": ITEMS[item][0], "unit_type": unit_type, "amount": amount, "billed_party": "Occupant"})
		settings.flags.ignore_permissions = True
		settings.save()
	apply_access_code_account(company)
	frappe.db.commit()
	return {"lawma_account": lawma, "items": list(ITEMS), "default_charges": len(settings.default_charges)}


def ensure_items(company, lawma) -> None:
	"""Create every charge Item (Estate Dues, LAWMA Fee, Access Code Service, Fine) and make sure
	each has this Company's income account, so a fresh install or a new estate gets them all."""
	rename_dues_item()
	income = frappe.db.get_value("Company", company, "default_income_account")
	for name, (kind, group) in ITEMS.items():
		account = lawma if kind == "LAWMA" else income
		if not frappe.db.exists("Item", name):
			item = frappe.get_doc(
				{"doctype": "Item", "item_code": name, "item_name": name, "item_group": group, "stock_uom": "Nos", "is_stock_item": 0, "include_item_in_manufacturing": 0}
			)
			item.append("item_defaults", {"company": company, "income_account": account})
			if name == ACCESS_CODE_ITEM:
				item.estate_access_code_charge = 1
			item.insert(ignore_permissions=True)
		elif not frappe.db.exists("Item Default", {"parent": name, "company": company}):
			item = frappe.get_doc("Item", name)
			item.append("item_defaults", {"company": company, "income_account": account})
			item.flags.ignore_permissions = True
			item.save()


def ensure_vacant_item(company) -> None:
	"""The "Vacant unit charge" Item (its own line, booked to the estate dues income account), for an estate that set up
	billing before the item existed. Touches no other Item."""
	name = "Vacant unit charge"
	income = frappe.db.get_value("Company", company, "default_income_account")
	if not frappe.db.exists("Item Group", "Recurring Dues"):
		frappe.get_doc({"doctype": "Item Group", "item_group_name": "Recurring Dues", "parent_item_group": "All Item Groups"}).insert(ignore_permissions=True)
	if not frappe.db.exists("Item", name):
		item = frappe.get_doc({"doctype": "Item", "item_code": name, "item_name": name, "item_group": "Recurring Dues", "stock_uom": "Nos", "is_stock_item": 0, "include_item_in_manufacturing": 0})
		item.append("item_defaults", {"company": company, "income_account": income})
		item.insert(ignore_permissions=True)
	elif not frappe.db.exists("Item Default", {"parent": name, "company": company}):
		item = frappe.get_doc("Item", name)
		item.append("item_defaults", {"company": company, "income_account": income})
		item.flags.ignore_permissions = True
		item.save()


def rename_dues_item() -> bool:
	"""The dues Item used to be called "Estate Dues". Frappe's own rename moves every link to it (default charges,
	unit charge settings, levy runs, invoice lines); the Item name, code and description follow. Safe to re-run."""
	if frappe.db.exists("Item", OLD_DUES_ITEM) and not frappe.db.exists("Item", DUES_ITEM):
		frappe.rename_doc("Item", OLD_DUES_ITEM, DUES_ITEM, force=True)
	if frappe.db.exists("Item", DUES_ITEM):
		frappe.db.set_value("Item", DUES_ITEM, {"item_name": DUES_ITEM, "description": DUES_DESCRIPTION})
		return True
	return False


def ensure_lawma_account(company, abbr) -> str:
	return _ensure_liability_account(company, abbr, LAWMA_ACCOUNT)


def _ensure_liability_account(company, abbr, account_name) -> str:
	name = f"{account_name} - {abbr}"
	if frappe.db.exists("Account", name):
		return name
	parent = frappe.db.get_value("Account", {"company": company, "account_name": "Current Liabilities", "is_group": 1}, "name")
	if not parent:
		frappe.throw(f"{company} has no 'Current Liabilities' account group to put {account_name} under.")
	return frappe.get_doc(
		{"doctype": "Account", "account_name": account_name, "company": company, "parent_account": parent, "is_group": 0, "account_type": "", "root_type": "Liability"}
	).insert(ignore_permissions=True).name


def apply_access_code_account(company):
	"""Configuration only: point the Access Code Service Item's default account for this
	Company at estate income, or at a liability account payable to Flexsource (like LAWMA),
	following Estate Settings > Access-code charge is. Billing logic is unchanged."""
	if not frappe.db.exists("Item", ACCESS_CODE_ITEM) or not frappe.db.exists("Estate Settings", company):
		return None
	treatment = frappe.db.get_value("Estate Settings", company, "access_code_income_treatment") or "Estate income"
	if treatment == "Payable to Flexsource":
		account = _ensure_liability_account(company, frappe.db.get_value("Company", company, "abbr"), ACCESS_CODE_ACCOUNT)
	else:
		account = frappe.db.get_value("Company", company, "default_income_account")
	frappe.db.set_value("Estate Settings", company, "access_code_liability_account", account if treatment == "Payable to Flexsource" else None)
	item = frappe.get_doc("Item", ACCESS_CODE_ITEM)
	row = next((r for r in item.item_defaults if r.company == company), None)
	if row:
		row.income_account = account
	else:
		item.append("item_defaults", {"company": company, "income_account": account})
	item.flags.ignore_permissions = True
	item.save()
	return account
