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
		for key in ("fails", "used"):  # the cache outlives a test run: start every test with no wrong tries and no used code
			frappe.cache.delete_value(f"estavo_console_code_{key}:{self.operator}")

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

		request = {"action": "platform_settings", "args": {}, "operator": "o@example.com", "ts": 1, "confirm": "", "site": "s", "session": "ab" * 16}
		expected = hmac.new(b"k" * 64, json.dumps(request, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()
		self.assertEqual(console_runner._sign(b"k" * 64, request), expected)

	def test_the_request_names_this_site_and_carries_a_digest_of_the_session_not_the_session(self):
		self.as_operator()
		with patch.object(console_runner, "_ask", return_value={"ok": True, "confirm_token": "1.x", "preview": {}}) as ask:
			console_runner.preview("platform_settings")
		req = ask.call_args.args[0]
		self.assertEqual(req["site"], frappe.local.site)
		self.assertRegex(req["session"], r"^[0-9a-f]{32}$")
		self.assertNotEqual(req["session"], frappe.session.sid)

	def _give_totp(self):
		import pyotp
		from frappe.twofactor import set_default
		from frappe.utils.password import encrypt

		secret = pyotp.random_base32()
		set_default(self.operator + "_otpsecret", encrypt(secret))
		return pyotp.TOTP(secret)

	ARGS = {"tenant": "demo-estate", "email": "a@b.example", "reason": "called back on the number on file"}

	def test_a_two_factor_reset_needs_the_operators_own_current_code(self):
		totp = self._give_totp()
		self.as_operator()
		with patch.object(console_runner, "_ask", return_value={"ok": True, "exit": 0, "output": ""}) as ask:
			for code in ("", "000000", "abcdef", None):
				with self.subTest(code=code), self.assertRaises(frappe.ValidationError):
					console_runner.confirm("staff_2fa_reset", "1.x", self.ARGS, code)
			ask.assert_not_called()
			console_runner.confirm("staff_2fa_reset", "1.x", self.ARGS, totp.now())
		self.assertTrue(ask.call_args.args[0]["code_checked"])

	def test_a_code_cannot_be_used_twice_and_five_wrong_tries_lock_it(self):
		totp = self._give_totp()
		self.as_operator()
		frappe.cache.delete_value(f"estavo_console_code_fails:{self.operator}")
		frappe.cache.delete_value(f"estavo_console_code_used:{self.operator}")
		self.assertTrue(console_runner.check_code(totp.now()))
		self.assertFalse(console_runner.check_code(totp.now()))  # the same code again (this counts as one wrong try)
		for _ in range(console_runner.CODE_TRIES - 1):
			console_runner.check_code("000000")
		with self.assertRaises(frappe.ValidationError):
			console_runner.check_code(totp.now())  # locked, even for the right code
		frappe.cache.delete_value(f"estavo_console_code_fails:{self.operator}")

	def test_an_operator_with_no_authenticator_cannot_confirm_a_reset(self):
		self.as_operator()
		with patch.object(console_runner, "_ask") as ask, self.assertRaises(frappe.ValidationError):
			console_runner.confirm("staff_2fa_reset", "1.x", self.ARGS, "123456")
		ask.assert_not_called()

	def test_other_actions_do_not_ask_for_a_code(self):
		self.as_operator()
		with patch.object(console_runner, "_ask", return_value={"ok": True}) as ask:
			console_runner.confirm("backup_run", "1.x", {"name": "demo-estate"})
		self.assertFalse(ask.call_args.args[0]["code_checked"])

	def test_reach_says_whether_this_container_sees_the_key_and_the_socket_and_nothing_else(self):
		import pathlib
		import tempfile

		tmp = pathlib.Path(tempfile.mkdtemp())
		(tmp / "k").write_text("x")
		with patch.dict(frappe.local.conf, {"estavo_runner_key_file": str(tmp / "k"), "estavo_runner_socket": str(tmp / "none.sock")}):
			self.assertEqual(console_runner.reach(), {"key": True, "socket": False})
		with patch.dict(frappe.local.conf, {"estavo_runner_key_file": str(tmp / "missing"), "estavo_runner_socket": str(tmp / "none.sock")}):
			self.assertEqual(console_runner.reach(), {"key": False, "socket": False})

	def test_the_reachability_endpoint_answers_only_a_holder_of_the_key_and_everyone_else_gets_a_404(self):
		import pathlib
		import tempfile

		from estate_ops import runner_check

		tmp = pathlib.Path(tempfile.mkdtemp())
		(tmp / "k").write_text("k" * 64 + "\n")
		frappe.set_user("Guest")
		with patch.dict(frappe.local.conf, {"estavo_runner_key_file": str(tmp / "k"), "estavo_runner_socket": str(tmp / "none.sock")}):
			for header in (None, "", "nonsense", runner_check.token(b"x" * 64)):
				with self.subTest(header=header), patch.object(frappe, "get_request_header", return_value=header), self.assertRaisesRegex(frappe.ValidationError, "has no attribute 'reachable'"):
					console_runner.reachable()
			with patch.object(frappe, "get_request_header", return_value=runner_check.token(b"k" * 64)):
				self.assertEqual(console_runner.reachable(), {"key": True, "socket": False})
		with patch.dict(frappe.local.conf, {"estavo_runner_key_file": str(tmp / "missing")}), patch.object(frappe, "get_request_header", return_value="x"), self.assertRaisesRegex(frappe.ValidationError, "has no attribute"):
			console_runner.reachable()  # no key on this host yet: still looks like a missing method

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
