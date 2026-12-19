"""Generates estate_ops/fixtures/{workspace,workspace_sidebar,desktop_icon,number_card}.json.
Run: python3 tools/build_workspace_fixtures.py"""

import json
import os

OUT = os.path.join(os.path.dirname(__file__), "..", "estate_ops", "fixtures")
STAFF = ["Estate Administrator", "System Manager", "Estate Office"]
MODIFIED = "2026-11-10 12:00:00.000000"


def block(i, type_, **data):
	return {"id": f"b{i:02d}", "type": type_, "data": data}


# --- number cards -------------------------------------------------------------------------
def card(name, doctype=None, filters=None, method=None, color="#1a73e8"):
	c = {"doctype": "Number Card", "name": name, "label": name, "is_public": 1, "is_standard": 0, "show_percentage_stats": 0, "color": color, "function": "Count", "modified": MODIFIED}
	if method:
		c.update(type="Custom", method=method)
	else:
		c.update(type="Document Type", document_type=doctype, filters_json=json.dumps(filters or []))
	return c


CARDS = [
	card("Occupied units", "Unit", [["Unit", "status", "=", "Occupied", False]], color="#1a7f37"),
	card("Units in Grace", method="estate_ops.utils.workspace_cards.units_in_grace", color="#9a6700"),
	card("Units Suspended", method="estate_ops.utils.workspace_cards.units_suspended", color="#cf222e"),
	card("Active codes today", "Access Code", [["Access Code", "status", "=", "Active", False]]),
	card("Open issues", "Issue", [["Issue", "status", "=", "Open", False]], color="#cf222e"),
	card("Billed this month", method="estate_ops.utils.workspace_cards.billed_this_month", color="#1a73e8"),
	card("Collected this month", method="estate_ops.utils.workspace_cards.collected_this_month", color="#1a7f37"),
	card("Outstanding estate charges", method="estate_ops.utils.workspace_cards.outstanding_estate_charges", color="#9a6700"),
	card("Outstanding LAWMA", method="estate_ops.utils.workspace_cards.outstanding_lawma", color="#9a6700"),
	card("Credit held", method="estate_ops.utils.workspace_cards.credit_held", color="#1a73e8"),
	card("LAWMA owed to LAWMA", method="estate_ops.utils.workspace_cards.lawma_owed_to_lawma", color="#cf222e"),
	card("Gateway transactions today", method="estate_ops.utils.workspace_cards.gateway_transactions_today", color="#1a73e8"),
	card("Paystack Clearing balance", method="estate_ops.utils.workspace_cards.paystack_clearing_balance", color="#1a7f37"),
]


# --- workspaces ----------------------------------------------------------------------------
REPORT_REF = {"Access Code History": "Access Code", "Former Residents": "Contact", "LAWMA Defaulters": "LAWMA Defaulter",
	"Staff actions on related accounts": "Staff Action Log", "Accounts Receivable": "Sales Invoice", "General Ledger": "GL Entry",
	"Collections vs Billed": "Sales Invoice", "Income Excluding LAWMA": "Sales Invoice", "Profit and Loss Statement": "GL Entry", "Balance Sheet": "GL Entry"}


def link(label, to, kind="DocType", **extra):
	if kind == "Report":
		extra.setdefault("report_ref_doctype", REPORT_REF[to])
	return {"type": "Link", "label": label, "link_type": kind, "link_to": to, "onboard": 0, "is_query_report": 1 if kind == "Report" else 0, **extra}


def section(label):
	return {"type": "Card Break", "label": label, "hidden": 0}


def shortcut(label, to, kind="DocType", **extra):
	base = {"label": label, "type": kind, "link_to": to, "doc_view": "List" if kind == "DocType" else ""}
	base.update(extra)
	return base


def workspace(name, sequence, icon, roles, sections, cards, shortcuts, content_header):
	links, content, i = [], [block(0, "header", text=f'<span class="h4"><b>{content_header}</b></span>', col=12)], 1
	for c in cards:
		content.append(block(i, "number_card", number_card_name=c, col=3)); i += 1
	if shortcuts:
		content.append(block(i, "spacer", col=12)); i += 1
		for s in shortcuts:
			content.append(block(i, "shortcut", shortcut_name=s["label"], col=3)); i += 1
	if sections:
		content.append(block(i, "spacer", col=12)); i += 1
	for title, items in sections:
		links.append(section(title))
		links += items
		content.append(block(i, "card", card_name=title, col=4)); i += 1
	return {
		"doctype": "Workspace", "module": "Estate Ops", "name": name, "label": name, "title": name, "public": 1, "standard": 0, "is_hidden": 0, "type": "Workspace",
		"icon": icon, "sequence_id": sequence, "content": json.dumps(content), "modified": MODIFIED,
		"roles": [{"role": r} for r in roles], "links": links, "shortcuts": shortcuts,
		"number_cards": [{"label": c, "number_card_name": c} for c in cards],
	}


KINGSBAY = workspace(
	"Kingsbay Estate", -10, "building", STAFF,
	[
		("Residents", [link("Units", "Unit"), link("Buildings", "Building"), link("Blocks", "Block"), link("Unit Occupants", "Unit Occupant"),
			link("Onboard Resident (open a Unit, then Onboard Resident)", "Unit"), link("Former Residents", "Former Residents", "Report")]),
		("Access", [link("Access Codes", "Access Code"), link("Access Code History", "Access Code History", "Report")] ),
		("Billing", [link("Billing run log and exceptions", "Billing Run"), link("Levy Run", "Levy Run"), link("Infraction (fines)", "Infraction"),
			link("Unit Charge Settings (on the Unit)", "Unit Charge Setting"), link("LAWMA Defaulters", "LAWMA Defaulters", "Report")]),
		("Communication", [link("WhatsApp Message Log", "WhatsApp Message Log"), link("WhatsApp Template Status", "WhatsApp Template Status"), link("Issues", "Issue")]),
		("Settings", [link("Estate Settings", "Estate Settings"), link("Estate Payment Gateways", "Estate Payment Gateway"), link("Payments change log", "Gateway Change Log"), link("Infraction Types (optional tags for reports)", "Infraction Type"), link("Staff actions on related accounts", "Staff actions on related accounts", "Report")]),
	],
	["Occupied units", "Units in Grace", "Units Suspended", "Active codes today", "Open issues"],
	[shortcut("Gate page", "/gate", "URL", url="/gate"), shortcut("Estate Settings", "Estate Settings"), shortcut("Estate Payment Gateways", "Estate Payment Gateway")],
	"Kingsbay Estate",
)
ACCOUNTANT = workspace(
	"Finance Office", -9, "wallet", ["Finance Office", "System Manager"],
	[
		("Month-end", [link("Collections vs billed (by month)", "Collections vs Billed", "Report"), link("Income excluding LAWMA", "Income Excluding LAWMA", "Report"),
			link("Profit and Loss", "Profit and Loss Statement", "Report"), link("Balance Sheet", "Balance Sheet", "Report")]),
		("Online payments", [link("Gateway Transactions", "Gateway Transaction"), link("Gateway Events (raw webhooks)", "Gateway Event"), link("Estate Payment Gateways", "Estate Payment Gateway")]),
	],
	["Billed this month", "Collected this month", "Outstanding estate charges", "Outstanding LAWMA", "Credit held", "Gateway transactions today", "Paystack Clearing balance", "Units in Grace", "Units Suspended", "LAWMA owed to LAWMA"],
	[
		shortcut("Record a payment", "Payment Entry", doc_view="New"),
		shortcut("Bank Reconciliation", "Bank Reconciliation Tool", doc_view=""),
		shortcut("Unallocated payments / credit", "Payment Entry", stats_filter=json.dumps({"docstatus": 1, "payment_type": "Receive", "party_type": "Customer", "unallocated_amount": [">", 0]})),
		shortcut("Gateway Transactions", "Gateway Transaction"),
		shortcut("Billing Run (this month's exceptions)", "Billing Run"),
		shortcut("LAWMA Defaulters", "LAWMA Defaulters", "Report", report_ref_doctype="LAWMA Defaulter"),
		shortcut("LAWMA Fees Payable (General Ledger)", "/desk/query-report/General Ledger?account=LAWMA%20Fees%20Payable%20-%20KE&group_by=Group%20by%20Voucher%20(Consolidated)", "URL", url="/desk/query-report/General Ledger?account=LAWMA%20Fees%20Payable%20-%20KE&group_by=Group%20by%20Voucher%20(Consolidated)"),
		shortcut("Accounts Receivable ageing", "Accounts Receivable", "Report", report_ref_doctype="Sales Invoice"),
		shortcut("Statement of Account", "Process Statement Of Accounts"),
		shortcut("Levy Run", "Levy Run"),
		shortcut("Sales Invoices", "Sales Invoice"),
	],
	"Finance Office",
)
OFFICE = workspace(
	"Estate Office", -8, "users", ["Estate Office", "System Manager", "Estate Administrator"],
	[("Daily work", [link("Units", "Unit"), link("Unit Occupants", "Unit Occupant"), link("Onboard Resident (open a Unit, then Onboard Resident)", "Unit"),
		link("Issues", "Issue"), link("Access Code History", "Access Code History", "Report")])],
	["Open issues", "Occupied units"],
	[shortcut("Units", "Unit"), shortcut("Issues", "Issue")],
	"Estate Office",
)
WORKSPACES = [KINGSBAY, ACCOUNTANT, OFFICE]


ROOT = os.path.join(OUT, "..")

DOCK = {
	"doctype": "Dock", "name": "estate_ops", "app": "estate_ops", "standard": 1, "user": "", "docstatus": 0, "idx": 0, "owner": "Administrator",
	"modified_by": "Administrator", "creation": MODIFIED, "modified": MODIFIED,
	"items": [{"added": 0, "hidden": 0, "icon": "building", "link_to": "Estate Ops", "link_type": "Sidebar", "title": "Kingsbay Estate"}],  # the Estate Ops module sidebar: every workspace this user may see, then their doctypes and reports
}
os.makedirs(os.path.join(ROOT, "dock", "estate_ops"), exist_ok=True)
with open(os.path.join(ROOT, "dock", "estate_ops", "estate_ops.json"), "w") as f:
	json.dump(DOCK, f, indent=1, ensure_ascii=False); f.write("\n")

for name, data in (("workspace", WORKSPACES), ("number_card", CARDS)):
	with open(os.path.join(OUT, f"{name}.json"), "w") as f:
		json.dump(data, f, indent=1, ensure_ascii=False)
		f.write("\n")
print("written")
