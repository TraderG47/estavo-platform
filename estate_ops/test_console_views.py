"""Console v1 (spec 4.2): the operators' read-only screens. The figures come from estavo-hooks through the console's own credential, so
these tests stand in for it; they check who may see the screens, that nothing unvalidated reaches estavo-hooks, and that a missing ledger
shows as a message rather than breaking the page."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import console_views
from estate_ops.payments import hooks_client
from estate_ops.sso import OPERATOR_ROLE
from estate_ops.www.console import index as landing


class TestWho(IntegrationTestCase):
	def test_not_on_a_tenant_site(self):
		with patch.object(frappe, "conf", frappe._dict()):
			with self.assertRaises(frappe.DoesNotExistError):
				console_views.require_operator()

	def test_not_for_anyone_but_an_operator(self):
		with patch.object(frappe, "conf", frappe._dict(estavo_console=1)), patch("frappe.get_roles", return_value=["System Manager", "Estate Administrator"]):
			with self.assertRaises(frappe.PermissionError):
				console_views.require_operator()

	def test_an_operator_is_allowed(self):
		with patch.object(frappe, "conf", frappe._dict(estavo_console=1)), patch("frappe.get_roles", return_value=[OPERATOR_ROLE]):
			console_views.require_operator()

	def test_the_document_download_refuses_a_non_operator(self):
		with patch.object(frappe, "conf", frappe._dict(estavo_console=1)), patch("frappe.get_roles", return_value=["Estate Administrator"]):
			with self.assertRaises(frappe.PermissionError):
				console_views.document("demo-estate", "statement", "2027-01")


class TestReading(IntegrationTestCase):
	def test_a_ledger_that_cannot_be_reached_is_a_message(self):
		with patch.object(hooks_client, "call", side_effect=hooks_client.HooksError("estavo-hooks unreachable: ConnectionError")):
			self.assertEqual(console_views.clients(), {"error": "estavo-hooks unreachable: ConnectionError"})
			self.assertIn("error", console_views.platform())

	def test_a_client_id_is_checked_before_anything_is_asked(self):
		with patch.object(hooks_client, "call") as call:
			for bad in ("", "../x", "a/b", "A B", "x" * 80, "demo-estate?x=1"):
				self.assertEqual(console_views.client(bad), {"error": "no such client"}, bad)
			call.assert_not_called()

	def test_a_client_is_read_from_the_console_views_only(self):
		with patch.object(hooks_client, "call", return_value={"id": "demo-estate"}) as call:
			console_views.client("demo-estate")
			console_views.clients()
			console_views.platform()
		self.assertEqual([c.args for c in call.call_args_list], [("GET", "/v1/console/c/demo-estate"), ("GET", "/v1/console/clients"), ("GET", "/v1/console/platform")])

	def test_money(self):
		self.assertEqual(console_views.money(1234.5), "₦1,234.50")
		self.assertEqual(console_views.money(None), "-")


class TestDocuments(IntegrationTestCase):
	def setUp(self):
		for p in (patch.object(frappe, "conf", frappe._dict(estavo_console=1)), patch("frappe.get_roles", return_value=[OPERATOR_ROLE])):
			p.start()
			self.addCleanup(p.stop)

	def fetch(self, *args):
		with patch.object(hooks_client, "call_bytes", return_value=b"%PDF-1") as got:
			console_views.document(*args)
		return got

	def test_each_kind_asks_for_its_own_document(self):
		self.assertEqual(self.fetch("demo-estate", "statement", "2027-01").call_args.args[0], "/v1/console/c/demo-estate/statements/2027-01/statement")
		self.assertEqual(self.fetch("demo-estate", "invoice", "2027-01").call_args.args[0], "/v1/console/c/demo-estate/statements/2027-01/invoice")
		self.assertEqual(self.fetch("demo-estate", "renewal", "FLX-2027-12").call_args.args[0], "/v1/console/c/demo-estate/invoices/FLX-2027-12")
		self.assertEqual(self.fetch("demo-estate", "receipt", "RCT-2027-3").call_args.args[0], "/v1/console/c/demo-estate/receipts/RCT-2027-3")
		self.assertEqual(frappe.local.response["type"], "pdf")

	def test_anything_malformed_is_refused_before_it_is_asked(self):
		with patch.object(hooks_client, "call_bytes") as got:
			for args in (("demo-estate", "statement", "2027-1"), ("demo-estate", "statement", "../2027-01"), ("demo-estate", "other", "2027-01"),
			             ("demo/x", "statement", "2027-01"), ("demo-estate", "receipt", "x/../y"), ("demo-estate", "renewal", "")):
				with self.assertRaises(frappe.ValidationError, msg=str(args)):
					console_views.document(*args)
			got.assert_not_called()

	def test_a_missing_document_is_a_message(self):
		with patch.object(hooks_client, "call_bytes", side_effect=hooks_client.HooksError("x")):
			with self.assertRaises(frappe.ValidationError):
				console_views.document("demo-estate", "statement", "2027-01")


class TestLanding(IntegrationTestCase):
	def test_a_client_hooks_does_not_know_still_shows_with_its_open_link(self):
		rows = [{"site": "a.example.com", "open": "https://a/x"}, {"site": "b.example.com", "open": ""}]
		merged = landing.merge(rows, [{"site": "a.example.com", "id": "a", "balance": 5}])
		self.assertEqual(merged[0]["info"]["id"], "a")
		self.assertIsNone(merged[1]["info"])
		self.assertEqual(merged[0]["open"], "https://a/x")


class TestPagesRender(IntegrationTestCase):
	"""The three pages draw with real-shaped data (what estavo-hooks returns), with a missing ledger, and escape what they show."""
	CLIENT = {
		"id": "demo-estate", "name": "Demo <b>Estate</b>", "site": "demo-estate.flexsourceltd.com", "type": "estate", "environment": "test",
		"licence": {"status": "active", "payments_open": True, "present": True, "fields": {"plan": "flow", "serial": "L-1"}, "terms": {"unit_price": 100}},
		"wallet": {"balance": 1500.0, "expected_monthly_charge": 700.0, "target_balance": 2100.0, "required_prepayment": 150000.0, "prepaid": 150000.0,
		           "negative_since": None, "activated": True,
		           "entries": [{"id": 1, "kind": "credit", "category": "topup", "amount": 1500.0, "reference": "R1", "reason": "x", "by": "gabriel"}]},
		"split_status": "active", "subaccount": True, "subaccount_verified": True,
		"statements": [{"period": "2027-01", "issued_at": 1, "invoice_number": "FLX-2027-1"}],
		"invoices": [{"number": "FLX-2027-2", "kind": "renewal", "gross": 5000.0, "paid": False}],
		"receipts": [{"number": "RCT-2027-1", "amount": 1500.0, "paid_on": "2027-01-05"}],
		"alerts": [{"id": 3, "kind": "invoice_held", "detail": "no tax number"}],
	}
	PLATFORM = {"settings": {"in_force": {"registered": True, "inclusive": False, "rate": 7.5, "flexsource_tax_id": None},
	                         "rows": [{"key": "vat_rate", "label": "VAT rate (%)", "value": "7.5", "since": "2000-01-01", "set": True},
	                                  {"key": "flexsource_tax_id", "label": "Tax number", "value": "not set", "since": "", "set": False},
	                                  {"key": "bank_name", "label": "Bank", "value": "GTBANK", "since": "2026-12-26", "set": True},
	                                  {"key": "usd_ngn_rate", "label": "Naira per US dollar", "value": "1500", "since": "2027-01-05", "set": True}],
	                         "history": [{"key": "bank_name", "value": "GTBANK", "effective_from": "2026-12-26", "by": "gabriel.adeyemo@flexsourceltd.com", "reason": "start"}]},
	            "books": {"period": "2027-01", "credit_received_liability": 100.0, "income_recognised": 50.0, "vat_payable": 3.75, "invoices": 1},
	            "alerts": [{"id": 3, "kind": "invoice_held", "tenant": "demo", "environment": "test", "detail": "no tax number"}]}

	def render(self, name, **ctx):
		ctx.setdefault("money", console_views.money)
		template = frappe.get_template(f"www/console/{name}.html")  # the page's own block (the site's wrapper needs a web request)
		return "".join(template.blocks["page_content"](template.new_context(ctx)))

	def test_the_client_page(self):
		html = self.render("client", c=self.CLIENT, error=None)
		for needle in ("Prepaid subscription credit", "₦1,500.00", "FLX-2027-1", "RCT-2027-1", "console_views.document", "no tax number"):
			self.assertIn(needle, html)
		self.assertNotIn("<b>Estate</b>", html)  # escaped
		self.assertNotIn("wallet", html.lower())  # the client-facing word is credit

	def test_the_platform_page(self):
		html = self.render("platform", p=self.PLATFORM, error=None)
		for needle in ("7.5", "not set: no Tax Invoice is issued", "GTBANK", "from 2026-12-26", "Naira per US dollar", "Change them here", "₦100.00", "₦3.75", "Coming"):
			self.assertIn(needle, html)
		self.assertNotIn("&#34;GTBANK", html)  # shown as a person reads it, without JSON quotes
		self.assertNotIn("on the server today", html)  # the note that said the console would take over later

	def test_a_missing_ledger_still_draws(self):
		self.assertIn("unreachable", self.render("client", c={"error": "unreachable"}, error="unreachable"))
		self.assertIn("unreachable", self.render("platform", p={"error": "unreachable"}, error="unreachable"))
		html = self.render("index", error="unreachable", tenants=landing.merge([{"site": "a.example.com", "open": "https://a/x"}], []), full_name="Op")
		self.assertIn("a.example.com", html)
		self.assertIn("Open", html)
