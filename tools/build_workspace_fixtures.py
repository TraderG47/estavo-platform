"""Generates estate_ops/fixtures/{workspace,workspace_sidebar,desktop_icon,number_card}.json.
Run: python3 tools/build_workspace_fixtures.py"""

import json
import os

OUT = os.path.join(os.path.dirname(__file__), "..", "estate_ops", "fixtures")
STAFF = ["Estate Manager", "System Manager", "Estate Office"]
MODIFIED = "2026-11-09 12:00:00.000000"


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
	card("Unpaid invoices", "Sales Invoice", [["Sales Invoice", "docstatus", "=", 1, False], ["Sales Invoice", "outstanding_amount", ">", 0, False]], color="#9a6700"),
	card("Overdue invoices", "Sales Invoice", [["Sales Invoice", "docstatus", "=", 1, False], ["Sales Invoice", "status", "=", "Overdue", False]], color="#cf222e"),
	card("Draft payments", "Payment Entry", [["Payment Entry", "docstatus", "=", 0, False]]),
]


# --- workspaces ----------------------------------------------------------------------------
REPORT_REF = {"Access Code History": "Access Code", "Former Residents": "Contact", "LAWMA Defaulters": "LAWMA Defaulter",
	"Staff actions on related accounts": "Staff Action Log", "Accounts Receivable": "Sales Invoice", "General Ledger": "GL Entry"}


def link(label, to, kind="DocType", **extra):
	if kind == "Report":
		extra.setdefault("report_ref_doctype", REPORT_REF[to])
	return {"type": "Link", "label": label, "link_type": kind, "link_to": to, "onboard": 0, "is_query_report": 1 if kind == "Report" else 0, **extra}


def section(label):
	return {"type": "Card Break", "label": label, "hidden": 0}


def shortcut(label, to, kind="DocType", **extra):
	return {"label": label, "type": kind, "link_to": to, "doc_view": "List" if kind == "DocType" else "", **extra}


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
		("Billing", [link("Billing run log and exceptions", "Billing Run"), link("Levy Run", "Levy Run"),
			link("Unit Charge Settings (on the Unit)", "Unit Charge Setting"), link("LAWMA Defaulters", "LAWMA Defaulters", "Report")]),
		("Communication", [link("WhatsApp Message Log", "WhatsApp Message Log"), link("WhatsApp Template Status", "WhatsApp Template Status"), link("Issues", "Issue")]),
		("Settings", [link("Estate Settings", "Estate Settings"), link("Staff actions on related accounts", "Staff actions on related accounts", "Report")]),
	],
	["Occupied units", "Units in Grace", "Units Suspended", "Active codes today", "Open issues"],
	[shortcut("Gate page", "/gate", "URL", url="/gate")],
	"Kingsbay Estate",
)
ACCOUNTANT = workspace(
	"Estate Accountant", -9, "wallet", ["Estate Accountant", "System Manager"],
	[
		("Receivables", [link("Sales Invoice", "Sales Invoice"), link("Payment Entry", "Payment Entry"), link("Customer", "Customer"),
			link("Accounts Receivable", "Accounts Receivable", "Report"), link("General Ledger", "General Ledger", "Report")]),
		("Estate billing", [link("Billing run log and exceptions", "Billing Run"), link("Levy Run", "Levy Run"), link("LAWMA Defaulters", "LAWMA Defaulters", "Report")]),
		("Books", [link("Journal Entry", "Journal Entry"), link("Chart of Accounts", "Account"), link("Staff actions on related accounts", "Staff actions on related accounts", "Report")]),
	],
	["Unpaid invoices", "Overdue invoices", "Draft payments"],
	[shortcut("New Payment Entry", "Payment Entry"), shortcut("Sales Invoices", "Sales Invoice"), shortcut("Journal Entries", "Journal Entry"), shortcut("Customers", "Customer")],
	"Estate Accountant",
)
OFFICE = workspace(
	"Estate Office", -8, "users", ["Estate Office", "System Manager", "Estate Manager"],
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
