"""Desk workspaces: Estate, Finance Office, Estate Office."""

import json

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.portal import workspaces
from estate_ops.utils import workspace_cards
from estate_ops.utils.estate_test_fixtures import make_company


ACCOUNTANT_CARDS = ["Billed this month", "Collected this month", "Outstanding estate charges", "Outstanding LAWMA", "Credit held", "LAWMA owed to LAWMA"]


def make_user(*roles, user_type="System User"):
	email = f"ws.{frappe.generate_hash(length=8)}@workspace-test.example"
	frappe.get_doc({"doctype": "User", "email": email, "first_name": "T", "send_welcome_email": 0, "user_type": user_type, "roles": [{"role": r} for r in roles]}).insert(ignore_permissions=True)
	return email


def visible_workspaces(user):
	frappe.set_user(user)
	frappe.local.cache = {}  # Frappe memoises the visible workspaces per request, not per user
	frappe.clear_cache(user=user)
	try:
		return {p["name"] for p in frappe.boot.get_bootinfo()["workspaces"]["pages"]}
	finally:
		frappe.set_user("Administrator")


class TestWorkspaces(IntegrationTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_three_public_workspaces_with_their_role_restrictions(self):
		expected = {
			"Estate": {"Estate President", "Estate Administrator", "System Manager", "Estate Office"},
			"Finance Office": {"Finance Office", "System Manager"},
			"Estate Office": {"Estate Office", "Estate President", "Estate Administrator", "System Manager"},
		}
		for name, roles in expected.items():
			doc = frappe.get_doc("Workspace", name)
			self.assertEqual(doc.public, 1, name)
			self.assertEqual({r.role for r in doc.roles}, roles, name)
		self.assertLess(frappe.db.get_value("Workspace", "Estate", "sequence_id"), frappe.db.get_value("Workspace", "Estate Office", "sequence_id"))

	def test_estavo_sections_and_number_cards(self):
		doc = frappe.get_doc("Workspace", "Estate")
		sections = [l.label for l in doc.links if l.type == "Card Break"]
		self.assertEqual(sections, ["Residents", "Access", "Billing", "Communication", "Settings", "Gate guards"])
		labels = {l.label for l in doc.links}
		for needed in ("Units", "Buildings", "Blocks", "Former Residents", "Access Codes", "Access Code History", "Levy Run", "LAWMA Defaulters", "WhatsApp Message Log", "WhatsApp Template Status", "Issues", "Estate Settings", "Staff actions on related accounts", "Gates"):
			self.assertIn(needed, labels)
		self.assertEqual([c.number_card_name for c in doc.number_cards], ["Occupied units", "Units in Grace", "Units Suspended", "Active codes today", "Open issues", "Move-outs awaiting landlord", "Messages without a template"])
		self.assertTrue(any(s.url == "/gate" for s in doc.shortcuts))
		self.assertTrue(any(s.link_to == "Gate" and s.label == "Gates" for s in doc.shortcuts))  # tile on the Estate workspace
		blocks = json.loads(doc.content)
		self.assertEqual(sum(b["type"] == "number_card" for b in blocks), 7)
		for l in doc.links:  # every link points at something that exists
			if l.type == "Link":
				self.assertTrue(frappe.db.exists(l.link_type, l.link_to), (l.label, l.link_to))

	def test_every_number_card_works(self):
		for card in frappe.get_all("Number Card", filters={"name": ["in", ["Occupied units", "Units in Grace", "Units Suspended", "Active codes today", "Open issues", *ACCOUNTANT_CARDS]]}, pluck="name"):
			doc = frappe.get_doc("Number Card", card)
			self.assertEqual(doc.is_public, 1)
		self.assertIsInstance(workspace_cards.units_in_grace()["value"], int)
		self.assertIsInstance(workspace_cards.units_suspended()["value"], int)
		self.assertEqual(frappe.db.count("Number Card", {"name": ["in", ["Occupied units", "Units in Grace", "Units Suspended", "Active codes today", "Open issues", *ACCOUNTANT_CARDS]]}), 11)

	def test_each_role_sees_its_own_workspaces(self):
		manager, office, accountant, sysman = make_user("Estate Administrator"), make_user("Estate Office"), make_user("Finance Office"), make_user("System Manager")
		ours = {"Estate", "Finance Office", "Estate Office"}
		self.assertEqual(visible_workspaces(manager) & ours, {"Estate", "Estate Office"})
		self.assertEqual(visible_workspaces(office) & ours, {"Estate", "Estate Office"})
		self.assertEqual(visible_workspaces(accountant) & ours, {"Finance Office"})
		self.assertEqual(visible_workspaces(sysman) & ours, ours)

	def test_default_workspace_follows_the_role_and_a_personal_choice_is_kept(self):
		for roles, expected in ((("Estate Administrator",), "Estate"), (("System Manager",), "Estate"), (("Estate Office",), "Estate Office"), (("Finance Office",), "Finance Office")):
			self.assertEqual(frappe.db.get_value("User", make_user(*roles), "default_workspace"), expected, roles)
		user = make_user("Estate Office")
		frappe.db.set_value("User", user, "default_workspace", "Home")
		workspaces.apply_to_user(frappe.get_doc("User", user))
		self.assertEqual(frappe.db.get_value("User", user, "default_workspace"), "Home")

	def test_the_accountant_has_stock_manufacturing_hr_and_the_rest_hidden_but_keeps_buying(self):
		accountant, manager = make_user("Finance Office"), make_user("Estate Administrator")
		blocked = set(frappe.get_all("Block Module", filters={"parent": accountant}, pluck="module"))
		for module in ("Stock", "Manufacturing", "CRM", "Projects", "Assets", "Support"):
			if frappe.db.exists("Module Def", module):
				self.assertIn(module, blocked, module)
		self.assertNotIn("Buying", blocked)  # kept for expenses; neither a save nor a migrate may re-block it
		workspaces.apply_to_user(frappe.get_doc("User", accountant))
		self.assertNotIn("Buying", set(frappe.get_all("Block Module", filters={"parent": accountant}, pluck="module")))
		self.assertEqual(frappe.get_all("Block Module", filters={"parent": manager}), [])  # nobody else loses modules
		self.assertFalse({"Stock", "Manufacturing"} & visible_workspaces(accountant))

	def test_estate_ops_is_on_the_apps_screen_and_dock_for_staff_only(self):
		hook = frappe.get_hooks("add_to_apps_screen", app_name="estate_ops")[0]
		self.assertEqual((hook["name"], hook["sequence_id"]), ("estate_ops", 0))
		for roles, allowed in ((("Estate Office",), True), (("Finance Office",), True), (("Customer",), False)):
			user = make_user(*roles, user_type="System User" if allowed else "Website User")
			frappe.set_user(user)
			self.assertEqual(workspaces.check_app_permission(), allowed, roles)
			frappe.set_user("Administrator")
		dock = frappe.get_doc("Dock", "estate_ops")
		self.assertEqual([(i.link_type, i.link_to) for i in dock.items], [("Sidebar", "Estate Ops")])

	def test_accountant_workspace_matches_the_brief(self):
		doc = frappe.get_doc("Workspace", "Finance Office")
		self.assertEqual(
			[s.label for s in doc.shortcuts],
			["Record a payment", "Bank Reconciliation", "Unallocated payments / credit", "Gateway Transactions", "Billing Run (this month's exceptions)", "LAWMA Defaulters",
			"LAWMA Fees Payable (General Ledger)", "Accounts Receivable ageing", "Statement of Account", "Levy Run", "Sales Invoices"],
		)
		self.assertEqual(
			[c.number_card_name for c in doc.number_cards],
			["Billed this month", "Collected this month", "Outstanding estate charges", "Outstanding LAWMA", "Credit held", "Gateway transactions today", "Paystack Clearing balance", "Units in Grace", "Units Suspended", "LAWMA owed to LAWMA", "Missed-payment checks switched off"],
		)
		self.assertEqual([l.label for l in doc.links if l.type == "Card Break"], ["Month-end", "Online payments"])
		self.assertEqual(
			[l.link_to for l in doc.links if l.type == "Link"],
			["Collections vs Billed", "Income Excluding LAWMA", "Profit and Loss Statement", "Balance Sheet", "Gateway Transaction", "Gateway Event", "Estate Payment Gateway"],
		)
		self.assertFalse(frappe.db.exists("Number Card", "Draft payments"))
		for l in doc.links:
			if l.type == "Link" and l.link_type == "Report":
				self.assertTrue(frappe.db.exists("Report", l.link_to), l.link_to)
			elif l.type == "Link":
				self.assertTrue(frappe.db.exists("DocType", l.link_to), l.link_to)
		unallocated = next(s for s in doc.shortcuts if s.label.startswith("Unallocated"))
		self.assertIn("unallocated_amount", unallocated.stats_filter)
		self.assertEqual(next(s for s in doc.shortcuts if s.label == "Record a payment").doc_view, "New")
		self.assertIn("LAWMA%20Fees%20Payable", next(s for s in doc.shortcuts if s.label.startswith("LAWMA Fees")).url)

	def test_accountant_cards_return_money(self):
		for fn in ("billed_this_month", "collected_this_month", "outstanding_estate_charges", "outstanding_lawma", "credit_held", "lawma_owed_to_lawma"):
			out = getattr(workspace_cards, fn)()
			self.assertEqual(out["fieldtype"], "Currency", fn)
			self.assertIsInstance(out["value"], float, fn)
		for name in ACCOUNTANT_CARDS:
			method = frappe.db.get_value("Number Card", name, "method")
			self.assertTrue(frappe.get_attr(method), name)

	def test_paystack_clearing_balance_counts_the_live_account_as_well_as_the_test_one(self):
		from estate_ops.payments import accounting

		company = make_company("Workspace Test Estate")  # not the estate's own company: a fresh site has none
		live = accounting._ensure_account(company, "Paystack Clearing", ["Bank Accounts"], "Asset", "Bank")
		sandbox = accounting._ensure_account(company, "Paystack Clearing (Test)", ["Bank Accounts"], "Asset", "Bank")
		cash = frappe.db.get_value("Account", {"company": company, "account_type": "Cash", "is_group": 0}, "name")
		cost_center = frappe.get_cached_value("Company", company, "cost_center")
		before = workspace_cards.paystack_clearing_balance()["value"]
		for account, amount in ((live, 700), (sandbox, 50)):
			je = frappe.get_doc(
				{"doctype": "Journal Entry", "voucher_type": "Journal Entry", "company": company, "posting_date": frappe.utils.today(),
				"accounts": [{"account": account, "debit_in_account_currency": amount, "cost_center": cost_center}, {"account": cash, "credit_in_account_currency": amount, "cost_center": cost_center}]}
			)
			je.insert(ignore_permissions=True)
			je.submit()
		self.assertEqual(workspace_cards.paystack_clearing_balance()["value"] - before, 750)  # the live 700 is no longer missed
		self.assertEqual(workspace_cards.paystack_clearing_balance()["fieldtype"], "Currency")

	def test_paystack_clearing_balance_counts_the_test_and_live_ledgers_and_is_on_the_accountant_workspace(self):
		from estate_ops.payments import accounting

		company = make_company("Workspace Test Estate")  # not the estate's own company: a fresh site has none
		live = accounting._ensure_account(company, "Paystack Clearing", ["Bank Accounts"], "Asset", "Bank")
		test = accounting._ensure_account(company, "Paystack Clearing (Test)", ["Bank Accounts"], "Asset", "Bank")
		cash = frappe.db.get_value("Account", {"company": company, "account_type": "Cash", "is_group": 0}, "name")
		cost_center = frappe.get_cached_value("Company", company, "cost_center")
		before = workspace_cards.paystack_clearing_balance()["value"]
		for account, amount in ((live, 400), (test, 20)):
			je = frappe.get_doc(
				{"doctype": "Journal Entry", "voucher_type": "Journal Entry", "company": company, "posting_date": frappe.utils.today(),
				"accounts": [{"account": account, "debit_in_account_currency": amount, "cost_center": cost_center}, {"account": cash, "credit_in_account_currency": amount, "cost_center": cost_center}]}
			)
			je.insert(ignore_permissions=True)
			je.submit()
		self.assertEqual(workspace_cards.paystack_clearing_balance()["value"] - before, 420)
		self.assertIn("Paystack Clearing balance", [c.number_card_name for c in frappe.get_doc("Workspace", "Finance Office").number_cards])
		self.assertEqual(frappe.db.get_value("Number Card", "Paystack Clearing balance", "method"), "estate_ops.utils.workspace_cards.paystack_clearing_balance")

	def test_month_end_reports_run(self):
		from estate_ops.estate_ops.report.collections_vs_billed import collections_vs_billed
		from estate_ops.estate_ops.report.income_excluding_lawma import income_excluding_lawma

		f = {"from_date": "2020-01-01", "to_date": "2030-12-31"}
		for module in (collections_vs_billed, income_excluding_lawma):
			columns, data = module.execute(f)
			self.assertTrue(columns)
			self.assertIsInstance(data, list)
		for r in income_excluding_lawma.execute(f)[1]:
			self.assertNotIn("LAWMA", r["account"])


class TestNoDeadReferences(IntegrationTestCase):
	"""26 Dec: a number card pointing at a removed method (Squad's clearing balance) made every workspace that showed it fail to open. Nothing on
	the desk may point at something that is not there: every number card method, every workspace card, shortcut and link, every chart."""

	def tearDown(self):
		frappe.db.rollback()

	def test_every_number_card_method_resolves(self):
		for card in frappe.get_all("Number Card", fields=["name", "method", "document_type"]):
			if card.method:
				frappe.get_attr(card.method)  # raises when it does not exist
			elif card.document_type:
				self.assertTrue(frappe.db.exists("DocType", card.document_type), card.name)

	def test_every_workspace_reference_exists(self):
		for name in frappe.get_all("Workspace", pluck="name"):
			doc = frappe.get_doc("Workspace", name)
			for row in doc.get("number_cards") or []:
				self.assertTrue(frappe.db.exists("Number Card", row.number_card_name), f"{name}: card {row.number_card_name}")
			for row in doc.get("shortcuts") or []:
				if row.type in ("DocType", "Report", "Page") and row.link_to:
					self.assertTrue(frappe.db.exists(row.type, row.link_to), f"{name}: shortcut {row.type} {row.link_to}")
			for row in doc.get("links") or []:
				if row.type == "Link" and row.link_type in ("DocType", "Report") and row.link_to:
					self.assertTrue(frappe.db.exists(row.link_type, row.link_to), f"{name}: link {row.link_type} {row.link_to}")

	def test_every_chart_points_at_something_that_exists(self):
		for chart in frappe.get_all("Dashboard Chart", fields=["name", "chart_type", "document_type", "report_name"]):
			if chart.chart_type == "Report" and chart.report_name:
				self.assertTrue(frappe.db.exists("Report", chart.report_name), chart.name)
			if chart.chart_type in ("Count", "Sum", "Average") and chart.document_type:
				self.assertTrue(frappe.db.exists("DocType", chart.document_type), chart.name)

	def test_the_patch_removes_a_dead_card_and_the_old_workspace_and_keeps_the_rest(self):
		from estate_ops.patches import retire_squad_workspace_leftovers as patch

		card = frappe.get_doc({"doctype": "Number Card", "name": "Squad Clearing balance", "label": "Squad Clearing balance", "type": "Custom", "is_standard": 0,
		                       "method": "estate_ops.utils.workspace_cards.squad_clearing_balance", "module": "Estate Ops"}).insert(ignore_permissions=True)
		old = frappe.get_doc({"doctype": "Workspace", "name": "Estate Accountant", "label": "Estate Accountant", "title": "Estate Accountant", "module": "Estate Ops",
		                      "public": 1, "content": "[]", "number_cards": [{"number_card_name": card.name, "label": card.label}]}).insert(ignore_permissions=True)
		self.assertTrue(frappe.db.exists("Workspace", old.name))
		patch.execute()
		self.assertFalse(frappe.db.exists("Number Card", "Squad Clearing balance"))
		self.assertFalse(frappe.db.exists("Workspace", "Estate Accountant"))
		self.assertTrue(frappe.db.exists("Workspace", "Finance Office"))  # the real ones are untouched
		self.assertTrue(frappe.db.exists("Number Card", "Paystack Clearing balance"))
		patch.execute()  # safe to run again
