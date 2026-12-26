"""The console's way to the ops runner (console v2): operators only, signed requests, preview then confirm, and every confirmed action logged."""
import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import console_runner
from estate_ops.sso import OPERATOR_ROLE
from estate_ops.utils.role_users import make_user


class TestConsoleRunner(IntegrationTestCase):
	def setUp(self):
		p = patch.dict(frappe.local.conf, {"estavo_console": 1})
		p.start()
		self.addCleanup(p.stop)
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(frappe.db.rollback)
		if not frappe.db.exists("Role", OPERATOR_ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": OPERATOR_ROLE}).insert(ignore_permissions=True)
		self.operator = make_user(OPERATOR_ROLE)

	def as_operator(self):
		frappe.set_user(self.operator)

	def test_only_an_operator_on_the_console_site_may_ask(self):
		frappe.set_user(make_user("Estate Administrator"))
		for fn, args in ((console_runner.forms, ()), (console_runner.preview, ("platform_settings",)), (console_runner.confirm, ("platform_settings", "x"))):
			with self.subTest(fn=fn.__name__), self.assertRaises(frappe.PermissionError):
				fn(*args)
		with patch.dict(frappe.local.conf, {"estavo_console": 0}):
			self.as_operator()
			with self.assertRaises(frappe.DoesNotExistError):
				console_runner.forms()

	def test_a_preview_asks_the_runner_with_the_operators_own_address_and_no_confirmation(self):
		self.as_operator()
		with patch.object(console_runner, "_ask", return_value={"ok": True, "confirm_token": "1.x", "preview": {}}) as ask:
			out = console_runner.preview("platform_setting", json.dumps({"key": "usd_ngn_rate", "value": "1650", "reason": "bank rate"}))
		req = ask.call_args.args[0]
		self.assertEqual((req["action"], req["operator"], req["confirm"]), ("platform_setting", frappe.db.get_value("User", self.operator, "email"), ""))
		self.assertEqual(req["args"]["value"], "1650")
		self.assertEqual(out["confirm_token"], "1.x")

	def test_a_confirmation_carries_the_token_and_is_logged(self):
		self.as_operator()
		before = frappe.db.count("Master Action Log", {"action": "Console action: backup_run"})
		with patch.object(console_runner, "_ask", return_value={"ok": True, "job": "abc", "state": "running"}) as ask:
			console_runner.confirm("backup_run", "123.sig", {"name": "demo-estate"})
		self.assertEqual(ask.call_args.args[0]["confirm"], "123.sig")
		self.assertEqual(frappe.db.count("Master Action Log", {"action": "Console action: backup_run"}), before + 1)

	def test_an_unknown_action_is_refused_here_before_the_runner_hears_of_it(self):
		self.as_operator()
		with patch.object(console_runner, "_ask") as ask, self.assertRaises(frappe.ValidationError):
			console_runner.preview("rm_rf")
		ask.assert_not_called()

	def test_the_request_is_signed_with_the_shared_key_exactly_as_the_runner_expects(self):
		import hashlib
		import hmac

		request = {"action": "platform_settings", "args": {}, "operator": "o@example.com", "ts": 1, "confirm": ""}
		expected = hmac.new(b"k" * 64, json.dumps(request, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()
		self.assertEqual(console_runner._sign(b"k" * 64, request), expected)

	def test_the_page_is_for_operators_only(self):
		from estate_ops.www.console import actions

		frappe.set_user("Guest")
		with self.assertRaises(frappe.Redirect):
			actions.get_context(frappe._dict())
		frappe.set_user(make_user("Estate Administrator"))
		with self.assertRaises(frappe.PermissionError):
			actions.get_context(frappe._dict())
		self.as_operator()
		ctx = actions.get_context(frappe._dict())
		self.assertIn("platform_setting", ctx.forms)
