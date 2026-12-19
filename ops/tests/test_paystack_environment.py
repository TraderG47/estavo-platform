"""ops/tenant.py paystack-key and paystack-environment (spec 6, phase 3b): keys kept apart, the switch guarded and logged."""
import json
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import tenant  # noqa: E402

TEST_KEY, LIVE_KEY = "sk_test_" + "a" * 40, "sk_live_" + "b" * 40

TENANT_YAML = """# a comment kept at the top
id: lagoon
short_code: LAG
site_name: lagoon.example.com
tenant_type: estate
status: active
bench: billing-main
payments:
  provider: paystack
"""


class Base(unittest.TestCase):
	def setUp(self):
		self.tmp = pathlib.Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.tmp)
		self.secrets = self.tmp / "secrets/hooks"
		self.secrets.mkdir(parents=True)
		(self.tmp / "ops/tenants").mkdir(parents=True)
		for name, value in (("STACK", self.tmp), ("HOOKS_SECRETS", self.secrets), ("REPO", self.tmp)):
			patcher = mock.patch.object(tenant, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)
		patcher = mock.patch.object(tenant, "_parse_key_file", side_effect=self.parse)
		patcher.start()
		self.addCleanup(patcher.stop)

	@staticmethod
	def parse(text):
		sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "services/hooks"))
		from estavo_hooks.config import parse_key_file
		return parse_key_file(text)


class TestKeys(Base):
	def test_each_key_only_as_its_own_environment(self):
		self.assertEqual(tenant.paystack_key("test", read=lambda _: TEST_KEY), {"environment": "test", "key": "stored"})
		self.assertEqual((self.secrets / "paystack-test.env").stat().st_mode & 0o777, 0o600)
		self.assertEqual(tenant.paystack_key("live", read=lambda _: LIVE_KEY)["key"], "stored")
		for env, key in (("test", LIVE_KEY), ("live", TEST_KEY), ("live", "pk_live_x"), ("test", "")):
			with self.subTest(env=env, key=key[:8]), self.assertRaises(SystemExit):
				tenant.paystack_key(env, read=lambda _, key=key: key)
		self.assertIn(TEST_KEY, (self.secrets / "paystack-test.env").read_text())  # unchanged by the refusals

	def test_nothing_is_printed(self):
		with mock.patch("sys.stdout") as out, mock.patch("sys.stderr") as err:
			tenant.paystack_key("test", read=lambda _: TEST_KEY)
			tenant.paystack_key_migrate()
		printed = "".join(str(c) for c in out.mock_calls + err.mock_calls)
		self.assertNotIn(TEST_KEY, printed)

	def test_migrate_moves_a_test_key_once(self):
		self.assertFalse(tenant.paystack_key_migrate()["migrated"])  # nothing there
		(self.secrets / "paystack_secret_key").write_text(TEST_KEY + "\n")
		self.assertTrue(tenant.paystack_key_migrate()["migrated"])
		self.assertFalse((self.secrets / "paystack_secret_key").exists())
		self.assertEqual(self.parse((self.secrets / "paystack-test.env").read_text()), TEST_KEY)
		(self.secrets / "paystack_secret_key").write_text(TEST_KEY)
		self.assertFalse(tenant.paystack_key_migrate()["migrated"])  # paystack-test.env exists: left alone

	def test_migrate_refuses_a_live_key(self):
		(self.secrets / "paystack_secret_key").write_text(LIVE_KEY)
		with self.assertRaises(SystemExit):
			tenant.paystack_key_migrate()
		self.assertTrue((self.secrets / "paystack_secret_key").exists())
		self.assertFalse((self.secrets / "paystack-test.env").exists())


class TestEnvironmentSwitch(Base):
	def setUp(self):
		super().setUp()
		self.path = self.tmp / "ops/tenants/lagoon.yaml"
		self.path.write_text(TENANT_YAML)
		self.t = {"id": "lagoon", "site_name": "lagoon.example.com", "payments": {"provider": "paystack"}}
		patcher = mock.patch.object(tenant.registry, "_check_one", return_value=[])
		self.check = patcher.start()
		self.addCleanup(patcher.stop)

	def switch(self, env="live", **kw):
		args = dict(confirm=True, requested_by="Gabriel", log_site=False)
		args.update(kw)
		with mock.patch("sys.stderr"):
			return tenant.paystack_environment(self.t, env, **args)

	def test_needs_confirm_and_who_asked(self):
		(self.secrets / "paystack-live.env").write_text(f"PAYSTACK_SECRET_KEY={LIVE_KEY}")
		for kw in ({"confirm": False}, {"requested_by": ""}, {"requested_by": " "}):
			with self.subTest(**kw), self.assertRaises(SystemExit):
				self.switch(**kw)
		self.assertEqual(self.path.read_text(), TENANT_YAML)

	def test_staging_or_kyc_mode_or_no_live_key_is_refused(self):
		with self.assertRaises(SystemExit):
			self.switch()  # no live key
		(self.secrets / "paystack-live.env").write_text(f"PAYSTACK_SECRET_KEY={TEST_KEY}")  # wrong kind
		with self.assertRaises(SystemExit):
			self.switch()
		(self.secrets / "paystack-live.env").write_text(f"PAYSTACK_SECRET_KEY={LIVE_KEY}")
		for extra in ({"staging": True}, {"payments": {"provider": "paystack", "allow_no_subaccount": True}}):
			self.t.update(extra)
			with self.subTest(extra=extra), self.assertRaises(SystemExit):
				self.switch()
			self.t = {"id": "lagoon", "site_name": "lagoon.example.com", "payments": {"provider": "paystack"}}
		self.assertEqual(self.path.read_text(), TENANT_YAML)

	def test_a_switch_is_written_and_logged(self):
		import yaml

		(self.secrets / "paystack-live.env").write_text(f"PAYSTACK_SECRET_KEY={LIVE_KEY}")
		self.assertEqual(self.switch(), {"tenant": "lagoon", "environment": "live", "changed": True})
		text = self.path.read_text()
		self.assertTrue(text.startswith("# a comment kept at the top\n"))
		pay = yaml.safe_load(text)["payments"]
		self.assertEqual(pay["environment"], "live")
		self.assertEqual((pay["environment_log"][-1]["from"], pay["environment_log"][-1]["to"], pay["environment_log"][-1]["requested_by"]),
		                 ("test", "live", "Gabriel"))
		log = [json.loads(x) for x in (self.tmp / "master-actions.jsonl").read_text().splitlines()]
		self.assertEqual((log[-1]["action"], log[-1]["tenant"], log[-1]["to"]), ("paystack-environment", "lagoon", "live"))
		self.assertNotIn(LIVE_KEY, text + json.dumps(log))

	def test_an_invalid_result_is_not_written(self):
		self.check.return_value = ["payments.environment: something"]
		(self.secrets / "paystack-live.env").write_text(f"PAYSTACK_SECRET_KEY={LIVE_KEY}")
		with self.assertRaises(SystemExit):
			self.switch()
		self.assertEqual(self.path.read_text(), TENANT_YAML)


if __name__ == "__main__":
	unittest.main()
