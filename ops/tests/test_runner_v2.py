"""Console v2 slice 2: licences, payment environment, WhatsApp numbers, entitlements and New client through the runner's allow-list."""
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "ops"))
sys.path.insert(0, str(REPO))
import registry  # noqa: E402
import runner  # noqa: E402
import tenant as tenant_cli  # noqa: E402

OP = "gabriel@estavo.example"


def clean(action, args):
	return runner.clean_args(action, args)


class TestLicenceActions(unittest.TestCase):
	def setUp(self):
		self.t = runner.tenants_known()[0]

	def test_a_staging_tenant_needs_no_words_a_real_client_needs_exactly_these(self):
		args = {"tenant": self.t, "kind": "term", "period": 2}
		with patch.object(runner, "staging", return_value=True):
			self.assertEqual(clean("licence_issue", args)["period"], 2)
		with patch.object(runner, "staging", return_value=False):
			with self.assertRaisesRegex(runner.Refused, f"{self.t} term 2"):
				clean("licence_issue", args)
			with self.assertRaises(runner.Refused):
				clean("licence_issue", {**args, "confirm_text": f"{self.t} term 3"})  # another period
			self.assertEqual(clean("licence_issue", {**args, "confirm_text": f"{self.t} term 2"})["period"], 2)

	def test_the_issue_command_carries_the_confirmation_and_the_operator(self):
		with patch.object(runner, "staging", return_value=False):
			a = clean("licence_issue", {"tenant": self.t, "kind": "flow", "units": 40, "terms": "unit_price=500,sweep_cap_percent=10", "confirm_text": f"{self.t} flow none"})
		argv = runner.command("licence_issue", a, OP)
		self.assertEqual(argv[2:5], ["issue", self.t, "--plan"])
		self.assertEqual(argv[5:7], ["flow", "--licensed-units"])
		self.assertIn("unit_price=500", argv)
		self.assertEqual(argv[-3:], ["--confirm", "--requested-by", OP])

	def test_a_demo_or_term_needs_its_period_and_a_plan_term_cannot_carry_an_option(self):
		with patch.object(runner, "staging", return_value=True):
			with self.assertRaisesRegex(runner.Refused, "period"):
				clean("licence_issue", {"tenant": self.t, "kind": "demo"})
			for bad in ("unit_price=500 --confirm", "--x=1", "a;b=1", "unit_price=5,;rm"):
				with self.subTest(bad=bad), self.assertRaises(runner.Refused):
					clean("licence_issue", {"tenant": self.t, "kind": "flow", "terms": bad})

	def test_renew_asks_for_its_own_words_for_a_real_client(self):
		with patch.object(runner, "staging", return_value=False):
			with self.assertRaisesRegex(runner.Refused, f"{self.t} renew 2"):
				clean("licence_renew", {"tenant": self.t, "years": 2})
			a = clean("licence_renew", {"tenant": self.t, "years": 2, "confirm_text": f"{self.t} renew 2"})
		self.assertEqual(runner.command("licence_renew", a, OP)[2:6], ["renew", self.t, "--years", "2"])


class TestPaymentsWhatsappAndFeatures(unittest.TestCase):
	def setUp(self):
		self.t = runner.tenants_known()[0]

	def test_going_live_needs_the_words_and_back_to_test_does_not(self):
		self.assertEqual(clean("paystack_environment", {"tenant": self.t, "environment": "test"})["environment"], "test")
		with self.assertRaisesRegex(runner.Refused, f"LIVE {self.t}"):
			clean("paystack_environment", {"tenant": self.t, "environment": "live"})
		a = clean("paystack_environment", {"tenant": self.t, "environment": "live", "confirm_text": f"LIVE {self.t}"})
		self.assertIn("--confirm", runner.command("paystack_environment", a, OP))

	def test_whatsapp_assign_checks_the_shapes_and_maps_the_kind_to_flags(self):
		base = {"tenant": self.t, "phone_number_id": "123456789012", "phone_number": "+2347000000000", "waba": "flexsource", "reason": "first client"}
		for bad in ({"phone_number": "07000000000"}, {"phone_number_id": "12ab"}, {"waba": "meta"}, {"kind": "free"}):
			with self.subTest(bad=bad), self.assertRaises(runner.Refused):
				clean("whatsapp_assign", {**base, "kind": "customer", **bad})
		argv = runner.command("whatsapp_assign", clean("whatsapp_assign", {**base, "kind": "reassign"}), OP)
		self.assertIn("--confirm", argv)
		self.assertEqual(argv[argv.index("--requested-by") + 1], OP)
		self.assertNotIn("--test-number", argv)
		argv = runner.command("whatsapp_assign", clean("whatsapp_assign", {**base, "kind": "test_number"}), OP)
		self.assertIn("--test-number", argv)

	def test_the_waba_owners_match_the_registry(self):
		self.assertEqual(runner.WABA_OWNERS, registry.WABA_OWNERS)

	def test_features_must_be_real_feature_keys_and_a_real_client_needs_words(self):
		from estate_ops.feature_list import FEATURES

		key = sorted(FEATURES)[0]
		with self.assertRaises(runner.Refused):
			clean("features_change", {"tenant": self.t, "change": "grant", "keys": "not_a_feature"})
		with patch.object(runner, "staging", return_value=False):
			with self.assertRaisesRegex(runner.Refused, f"{self.t} grant"):
				clean("features_change", {"tenant": self.t, "change": "grant", "keys": key})
			a = clean("features_change", {"tenant": self.t, "change": "grant", "keys": key, "confirm_text": f"{self.t} grant"})
		argv = runner.command("features_change", a, OP)
		self.assertEqual(argv[2:5], ["grant", self.t, key])
		self.assertEqual(argv[-3:], ["--confirm", "--requested-by", OP])

	def test_none_of_the_new_actions_asks_for_a_code_and_the_reads_are_reads(self):
		self.assertEqual(runner.NEEDS_CODE, frozenset({"staff_2fa_reset"}))
		for name in ("licence_show", "features_show"):
			self.assertEqual(runner.ACTIONS[name][1], "read")


class TestNewClient(unittest.TestCase):
	def setUp(self):
		self.d = tempfile.TemporaryDirectory()
		self.addCleanup(self.d.cleanup)
		self.dir = pathlib.Path(self.d.name)
		for f in (REPO / "ops/tenants").glob("*.yaml"):
			(self.dir / f.name).write_text(f.read_text())

	def make(self, **kw):
		args = dict(tid="acme-estate", name="Acme Estate", code="ACM", tenant_type="estate", site="acme.flexsourceltd.com", tenants_dir=self.dir)
		args.update(kw)
		return tenant_cli.new_client(**args)

	def test_it_writes_a_real_client_on_paystack_test_with_no_licence_and_no_number(self):
		out = self.make()
		data = registry.load(self.dir)["acme-estate"]
		self.assertEqual((out["committed"], data["staging"], data["payments"]["environment"], data["whatsapp"]["phone_number_id"], data.get("licences")), (False, False, "test", None, None))
		self.assertEqual((data["status"], data["tenant_type"], data["short_code"]), ("active", "estate", "ACM"))

	def test_it_never_overwrites_and_a_bad_registry_leaves_nothing_behind(self):
		self.make()
		with self.assertRaisesRegex(SystemExit, "already exists"):
			self.make()
		before = sorted(p.name for p in self.dir.iterdir())
		with self.assertRaises(SystemExit):
			self.make(tid="other-estate", code="ZZZ")  # a prefix that does not relate to the name
		self.assertEqual(sorted(p.name for p in self.dir.iterdir()), before)
		with self.assertRaises(SystemExit):
			self.make(tid="Bad_Id")
		with self.assertRaises(SystemExit):
			self.make(tid="x-estate", site="not a host")

	def test_provisioning_runs_the_idempotent_script_and_reports_a_failure(self):
		class R:
			def __init__(self, code):
				self.returncode, self.stdout, self.stderr = code, "", "boom"

		calls = []
		out = self.make(provision=True, run=lambda argv, **kw: calls.append(argv) or R(0))
		self.assertEqual((out["provisioned"], calls[0][-1]), (True, "acme-estate"))
		out = self.make(tid="beta-estate", name="Beta Estate", code="BET", site="beta.flexsourceltd.com", provision=True, run=lambda argv, **kw: R(1))
		self.assertEqual((out["provisioned"], "boom" in out["error"]), (False, True))

	def test_the_command_line_reaches_new_client_before_it_looks_for_a_tenant(self):
		with patch.object(tenant_cli, "new_client", return_value={"tenant": "x"}) as made, patch("builtins.print") as printed:
			tenant_cli.main(["new-client", "acme-estate", "--name", "Acme Estate", "--code", "ACM", "--type", "estate", "--site", "acme.flexsourceltd.com", "--requested-by", OP])
		self.assertEqual(made.call_args.args[:5], ("acme-estate", "Acme Estate", "ACM", "estate", "acme.flexsourceltd.com"))
		self.assertTrue(printed.called)

	def test_the_runner_action_is_a_background_job_and_validates_its_arguments(self):
		self.assertIn("new_client", runner.LONG)
		for bad in ({"id": "Bad Id"}, {"code": "acm"}, {"type": "hotel"}, {"site": "x"}):
			with self.subTest(bad=bad), self.assertRaises(runner.Refused):
				clean("new_client", {"id": "ok-client", "name": "Ok Client", "code": "OKC", "type": "estate", "site": "ok.flexsourceltd.com", **bad})
		argv = runner.command("new_client", clean("new_client", {"id": "ok-client", "name": "Ok Client", "code": "OKC", "type": "estate", "site": "ok.flexsourceltd.com"}), OP)
		self.assertIn("--provision", argv)
		self.assertEqual(argv[argv.index("--requested-by") + 1], OP)


if __name__ == "__main__":
	unittest.main()


class TestNetavoWebhook(unittest.TestCase):
	def setUp(self):
		self.d = tempfile.TemporaryDirectory()
		self.addCleanup(self.d.cleanup)
		self.dir = pathlib.Path(self.d.name) / "tenants"
		self.dir.mkdir()
		self.sec = pathlib.Path(self.d.name) / "secrets"
		for f in (REPO / "ops/tenants").glob("*.yaml"):
			(self.dir / f.name).write_text(f.read_text())
		self.tid = sorted(registry.load(self.dir))[0]
		self.t = registry.load(self.dir)[self.tid]
		self.file = pathlib.Path(self.d.name) / "s.txt"
		self.file.write_text("signing-secret-one-1234\n")

	def run_cmd(self, cid="sub_abc123", end=False):
		import contextlib
		import io
		with contextlib.redirect_stdout(io.StringIO()) as out:
			tenant_cli.netavo_webhook(self.t, cid, str(self.file), end, tenants_dir=self.dir, secrets_dir=self.sec)
		return out.getvalue()

	def test_it_writes_the_id_to_the_registry_and_the_secret_to_a_private_file_never_printing_it(self):
		out = self.run_cmd()
		self.assertNotIn("signing-secret", out)
		self.assertEqual(registry.load(self.dir)[self.tid]["netavo"]["connection_id"], "sub_abc123")
		f = self.sec / "sub_abc123.secret"
		self.assertEqual((f.read_text(), oct(f.stat().st_mode & 0o777)), ("signing-secret-one-1234", "0o600"))

	def test_a_new_secret_keeps_the_old_as_previous_until_the_overlap_is_ended(self):
		self.run_cmd()
		self.file.write_text("signing-secret-two-5678\n")
		self.run_cmd()
		self.assertEqual((self.sec / "sub_abc123.previous").read_text(), "signing-secret-one-1234")
		self.assertEqual((self.sec / "sub_abc123.secret").read_text(), "signing-secret-two-5678")
		self.run_cmd(end=True)
		self.assertFalse((self.sec / "sub_abc123.previous").exists())

	def test_a_bad_id_is_refused_and_a_connection_id_belongs_to_one_client(self):
		with self.assertRaises(SystemExit):
			self.run_cmd(cid="../x")
		self.run_cmd()
		others = [k for k in registry.load(self.dir) if k != self.tid]
		if others:
			path = self.dir / f"{others[0]}.yaml"
			path.write_text(path.read_text() + 'netavo:\n  connection_id: "sub_abc123"\n')
			with self.assertRaises(registry.RegistryError):
				registry.load(self.dir)
