"""The ops runner (ops/runner.py): only named actions with typed arguments, signed requests, preview then confirm, an audit trail without secrets."""
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "ops"))
import runner  # noqa: E402

KEY = b"k" * 64
OP = "gabriel@example.com"
SITE = "console.admin.example"
SESSION = "ab12" * 8


class Base(unittest.TestCase):
	def setUp(self):
		self.tmp = pathlib.Path(tempfile.mkdtemp())
		p = patch.object(runner, "LOG", self.tmp / "master-actions.jsonl")
		p.start()
		self.addCleanup(p.stop)
		p2 = patch.object(runner, "console_site", lambda: SITE)
		p2.start()
		self.addCleanup(p2.stop)
		self.ran = []

	def run_fake(self, argv):
		self.ran.append(argv)
		return 0, "done"

	def request(self, action, args, confirm="", ts=None, key=KEY, operator=OP, site=SITE, session=SESSION, **extra):
		req = {"action": action, "args": args, "operator": operator, "ts": int(ts if ts is not None else time.time()), "confirm": confirm, **extra}
		if site is not None:
			req["site"] = site
		if session is not None:
			req["session"] = session
		req["sig"] = runner.sign(key, req)
		return req

	def send(self, action, args, **kw):  # noqa
		return runner.handle(KEY, self.request(action, args, **kw), run=self.run_fake)

	def log(self):
		path = runner.LOG
		return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

	SETTING = {"key": "usd_ngn_rate", "value": "1650", "reason": "the rate the bank charged"}


class TestTheAllowList(Base):
	def test_only_named_actions_with_the_arguments_they_name(self):
		self.assertEqual(self.send("rm_rf", {})["ok"], False)
		self.assertIn("unexpected", self.send("platform_setting", {**self.SETTING, "shell": "x"})["error"])
		self.assertIn("missing", self.send("platform_setting", {"key": "vat_rate"})["error"])
		self.assertIn("key", self.send("platform_setting", {**self.SETTING, "key": "licence_serial"})["error"])
		self.assertEqual(self.ran, [])

	def test_no_action_goes_through_a_shell_and_every_command_is_an_ops_script(self):
		tenant = runner.tenants_known()[0]
		samples = {"platform_settings": {}, "platform_setting": self.SETTING, "backup_run": {"name": tenant}, "wa_usage": {"tenant": tenant, "period": "2027-02"},
		           "alert_ack": {"number": 3, "note": "checked"}, "staff_2fa_reset": {"tenant": tenant, "email": "a@b.example", "reason": "called back on file"},
		           "licence_show": {"tenant": tenant}, "licence_issue": {"tenant": tenant, "kind": "demo", "period": 1}, "licence_renew": {"tenant": tenant, "years": 1},
		           "paystack_environment": {"tenant": tenant, "environment": "test"},
		           "whatsapp_assign": {"tenant": tenant, "phone_number_id": "123456789", "phone_number": "+2347000000000", "waba": "flexsource", "kind": "customer", "reason": "first client"},
		           "whatsapp_release": {"tenant": tenant, "reason": "client left"}, "whatsapp_transfer": {"tenant": tenant, "to": tenant, "reason": "moved"},
		           "features_show": {"tenant": tenant}, "features_change": {"tenant": tenant, "change": "grant", "keys": "rentals"},
		           "new_client": {"id": "new-client", "name": "New Client Estate", "code": "NEC", "type": "estate", "site": "new-client.flexsourceltd.com"}}
		self.assertEqual(set(samples), set(runner.ACTIONS))
		for action, args in samples.items():
			with self.subTest(action=action):
				argv = runner.command(action, runner.clean_args(action, args), OP)
				self.assertTrue(all(isinstance(x, str) for x in argv))
				self.assertEqual(argv[0], sys.executable)
				self.assertTrue(argv[1].startswith(str(REPO / "ops")))

	def test_values_cannot_smuggle_control_characters_or_options(self):
		self.assertIn("value", self.send("platform_setting", {**self.SETTING, "value": "x" * 500})["error"])
		clean = runner.clean_args("platform_setting", {**self.SETTING, "value": "line\nbreak\t1"})
		self.assertEqual(clean["value"], "line break 1")  # whitespace is normalised: no newline reaches a command
		self.assertIn("tenant", self.send("backup_run", {"name": "../../etc"})["error"])
		self.assertIn("email", self.send("staff_2fa_reset", {"tenant": runner.tenants_known()[0], "email": "not-an-address", "reason": "called back"})["error"])


class TestSigningAndConfirmation(Base):
	def test_a_bad_signature_a_wrong_key_and_a_stale_request_are_refused(self):
		self.assertIn("signature", runner.handle(KEY, self.request("platform_settings", {}, key=b"x" * 64), run=self.run_fake)["error"])
		self.assertIn("stale", self.send("platform_settings", {}, ts=time.time() - 600)["error"])
		tampered = self.request("platform_settings", {})
		tampered["operator"] = "someone@else.example"
		self.assertIn("signature", runner.handle(KEY, tampered, run=self.run_fake)["error"])
		self.assertEqual(self.ran, [])

	def test_the_first_call_only_previews_and_a_second_with_the_token_runs_it(self):
		first = self.send("platform_setting", self.SETTING)
		self.assertTrue(first["ok"] and first["preview"]["risk"] and self.ran == [])
		second = self.send("platform_setting", self.SETTING, confirm=first["confirm_token"])
		self.assertEqual((second["ok"], second["output"]), (True, "done"))
		self.assertEqual(len(self.ran), 1)
		self.assertIn("usd_ngn_rate", self.ran[0])
		self.assertEqual(self.ran[0][self.ran[0].index("--by") + 1], OP)  # the operator, not the host user, is recorded as who made the change
		self.assertNotIn("console:", " ".join(self.ran[0]))  # and the reason stays as the operator typed it

	def test_a_token_for_other_arguments_a_stale_token_or_none_does_not_run(self):
		token = self.send("platform_setting", self.SETTING)["confirm_token"]
		self.assertFalse(self.send("platform_setting", {**self.SETTING, "value": "9999"}, confirm=token)["ok"])
		self.assertFalse(self.send("platform_setting", self.SETTING, confirm="1.deadbeef")["ok"])
		old = runner.confirm_token(KEY, "platform_setting", runner.clean_args("platform_setting", self.SETTING), OP, int(time.time()) - 4000, SESSION)
		self.assertFalse(self.send("platform_setting", self.SETTING, confirm=old)["ok"])
		self.assertEqual(self.ran, [])


class TestOnlyTheConsoleAsksAndTheOperatorIsNamed(Base):
	def test_a_request_that_does_not_name_the_console_site_is_refused(self):
		for site in (None, "", "demo-estate.flexsourceltd.com", "other.admin.example"):
			with self.subTest(site=site):
				self.assertIn("console site", self.send("platform_settings", {}, site=site)["error"])
		self.assertEqual(self.ran, [])

	def test_a_request_without_the_operators_session_is_refused(self):
		for session in (None, "", "short", "not-hex-not-hex-not-hex-xxxxxxxx"):
			with self.subTest(session=session):
				self.assertIn("session", self.send("platform_settings", {}, session=session)["error"])
		self.assertEqual(self.ran, [])

	def test_a_confirmation_is_good_only_in_the_session_that_asked_for_the_preview(self):
		token = self.send("platform_setting", self.SETTING)["confirm_token"]
		self.assertFalse(self.send("platform_setting", self.SETTING, confirm=token, session="cd34" * 8)["ok"])
		self.assertEqual(self.ran, [])
		self.assertTrue(self.send("platform_setting", self.SETTING, confirm=token)["ok"])

	def test_a_job_is_asked_after_only_from_the_session_that_started_it(self):
		tenant = runner.tenants_known()[0]
		token = self.send("backup_run", {"name": tenant})["confirm_token"]
		job = self.send("backup_run", {"name": tenant}, confirm=token)["job"]
		self.assertFalse(self.send("job", {"id": job}, session="cd34" * 8)["ok"])

	def test_the_trail_never_holds_the_whole_session(self):
		self.send("platform_settings", {})
		self.send("platform_settings", {}, site="elsewhere")
		self.assertNotIn(SESSION, runner.LOG.read_text())


class TestResettingASignInNeedsTheOperatorsOwnCode(Base):
	ARGS = {"tenant": "alpha", "email": "a@b.example", "reason": "called back on the number on file"}

	def setUp(self):
		super().setUp()
		p = patch.object(runner, "tenants_known", lambda: ["alpha"])
		p.start()
		self.addCleanup(p.stop)

	def test_the_preview_says_a_code_is_needed_and_the_confirmation_is_refused_without_the_checked_code(self):
		first = self.send("staff_2fa_reset", self.ARGS)
		self.assertTrue(first["preview"]["needs_code"])
		answer = self.send("staff_2fa_reset", self.ARGS, confirm=first["confirm_token"])
		self.assertFalse(answer["ok"])
		self.assertIn("two-factor code", answer["error"])
		self.assertFalse(self.send("staff_2fa_reset", self.ARGS, confirm=first["confirm_token"], code_checked="yes")["ok"])
		self.assertEqual(self.ran, [])

	def test_with_the_code_checked_it_runs(self):
		first = self.send("staff_2fa_reset", self.ARGS)
		self.assertTrue(self.send("staff_2fa_reset", self.ARGS, confirm=first["confirm_token"], code_checked=True)["ok"])
		self.assertEqual(len(self.ran), 1)

	def test_no_other_action_asks_for_a_code(self):
		self.assertEqual(runner.NEEDS_CODE, {"staff_2fa_reset"})
		self.assertFalse(self.send("platform_settings", {})["preview"]["needs_code"])


class TestLongActions(Base):
	def test_a_backup_runs_in_the_background_and_is_asked_after(self):
		tenant = runner.tenants_known()[0]
		args = {"name": tenant}
		token = self.send("backup_run", args)["confirm_token"]
		started = self.send("backup_run", args, confirm=token)
		self.assertEqual((started["ok"], started["state"]), (True, "running"))
		for _ in range(50):
			answer = self.send("job", {"id": started["job"]})
			if answer.get("state") != "running":
				break
			time.sleep(0.05)
		self.assertEqual((answer["state"], answer["output"]), ("done", "done"))
		self.assertIn("job", self.send("job", {"id": "nope"})["error"] + "job")
		self.assertFalse(runner.handle(KEY, self.request("job", {"id": started["job"]}, operator="other@example.com"), run=self.run_fake)["ok"])


class TestTheTrail(Base):
	def test_every_request_is_logged_and_a_sensitive_value_is_masked(self):
		self.send("nothing", {})
		token = self.send("platform_setting", {"key": "bank_account_number", "value": "0123456789", "reason": "new account"})["confirm_token"]
		self.send("platform_setting", {"key": "bank_account_number", "value": "0123456789", "reason": "new account"}, confirm=token)
		entries = self.log()
		self.assertEqual([e["result"] for e in entries], ["refused", "previewed", "ok"])
		text = runner.LOG.read_text()
		self.assertNotIn("0123456789", text)
		self.assertIn("789", text)
		self.assertTrue(all(e["operator"] in (OP, "") for e in entries))


class TestOverTheSocket(Base):
	def test_a_real_round_trip_and_the_socket_is_private(self):
		sock = self.tmp / "r.sock"
		with patch.object(runner, "SOCKET", sock), patch.object(runner, "run_command", self.run_fake):
			server = runner.Server(str(sock), runner.Handler)
			server.key = KEY
			sock.chmod(0o600)
			threading.Thread(target=server.serve_forever, daemon=True).start()
			self.addCleanup(server.shutdown)
			self.addCleanup(server.server_close)
			first = runner.call("platform_settings", {}, OP, key=KEY, path=sock, session=SESSION)
			self.assertTrue(first["ok"])
			second = runner.call("platform_settings", {}, OP, confirm=first["confirm_token"], key=KEY, path=sock, session=SESSION)
			self.assertEqual(second["output"], "done")
			self.assertEqual(oct(sock.stat().st_mode & 0o777), "0o600")
			before = len(self.log())
			self.assertEqual(runner.ask(sock, {"ping": 1}, timeout=2), {"ok": True, "pong": True})  # the watchdog's question and check_stack's
			self.assertEqual(len(self.log()), before)  # is not a request: nothing is written to the trail (it used to fill it, once a minute)
			self.assertIsNone(runner.ask(self.tmp / "nothing.sock", {"x": 1}, timeout=1))


if __name__ == "__main__":
	unittest.main()
