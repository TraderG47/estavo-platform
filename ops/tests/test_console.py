"""ops/console.py (spec 4.4): the client secret files, the calls it makes, and the rules (a reason to revoke, everywhere on removal)."""
import io
import json
import os
import pathlib
import shutil
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import console  # noqa: E402
import registry  # noqa: E402

TENANTS = {
	"alpha": {"id": "alpha", "site_name": "alpha.example.com", "bench": "billing-main", "status": "active"},
	"beta": {"id": "beta", "site_name": "beta.example.com", "bench": "billing-main", "status": "active"},
	"gone": {"id": "gone", "site_name": "gone.example.com", "bench": "billing-main", "status": "suspended"},
}


class Base(unittest.TestCase):
	def setUp(self):
		self.tmp = pathlib.Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.tmp)
		self.calls = []
		for target, value in (("STACK", self.tmp), ("BENCH", "billing-main")):
			p = mock.patch.object(console, target, value)
			p.start()
			self.addCleanup(p.stop)
		p = mock.patch.object(console, "console_site", return_value="master.admin.flexsource.internal")
		p.start()
		self.addCleanup(p.stop)
		p = mock.patch.object(console.registry, "load", return_value=TENANTS)
		p.start()
		self.addCleanup(p.stop)
		p = mock.patch.object(console, "stack", side_effect=self.fake_stack)
		p.start()
		self.addCleanup(p.stop)

	def fake_stack(self, *args, check=True):
		self.calls.append(args)
		if args[:3] == ("exec", "-T", "backend") and "execute" in args:
			return '{"ok": true}\n'
		return "yes\n" if "test -f" in " ".join(args) else ""

	def run_cli(self, *argv):
		out = io.StringIO()
		with redirect_stdout(out):
			console.main(list(argv))
		return out.getvalue()

	def bench_calls(self):
		# ("exec", "-T", "backend", "bench", "--site", SITE, "execute", METHOD, "--kwargs", JSON)
		return [(c[5], c[7], json.loads(c[9]) if len(c) > 9 else None) for c in self.calls if "execute" in c]


class TestSecrets(Base):
	def test_a_client_secret_is_made_once_mode_600_and_never_shown(self):
		path = self.tmp / "secrets/sites/alpha.example.com.sso-secret"
		self.assertTrue(console.new_client_secret(path))
		first = path.read_text()
		self.assertEqual((len(first), stat.S_IMODE(path.stat().st_mode)), (64, 0o600))
		self.assertFalse(console.new_client_secret(path))
		self.assertEqual(path.read_text(), first)  # kept
		out = self.run_cli("register-client", "alpha")
		self.assertNotIn(first, out)
		self.assertNotIn(path.read_text(), out)

	def test_the_redirect_uri_is_the_tenants_admin_name(self):
		self.assertEqual(console.redirect_uri("alpha", "8044"), "https://alpha.admin.flexsource.internal:8044/api/method/estate_ops.sso.callback")


class TestCommands(Base):
	def test_register_a_tenant_registers_its_client_and_turns_sso_on_for_its_site(self):
		out = json.loads(self.run_cli("register-client", "alpha"))
		self.assertEqual((out["tenant"], out["client_id"], out["secret"]), ("alpha", "alpha.example.com", "created"))
		site, method, kwargs = self.bench_calls()[0]
		self.assertEqual((site, method), ("master.admin.flexsource.internal", "estate_ops.sso.register_client"))
		self.assertEqual(kwargs["secret_file"], "/run/estavo-secrets/alpha.example.com.sso-secret")  # a path, never the secret
		self.assertEqual(kwargs["redirect_uris"], [console.redirect_uri("alpha")])
		self.assertIn(("exec", "-T", "backend", "bench", "--site", "alpha.example.com", "set-config", "estavo_sso_enabled", "1", "-p"), self.calls)
		self.assertEqual(json.loads(self.run_cli("register-client", "alpha"))["secret"], "kept")

	def test_all_means_every_active_tenant(self):
		lines = [json.loads(l) for l in self.run_cli("register-client", "--all").splitlines()]
		self.assertEqual([l["tenant"] for l in lines], ["alpha", "beta"])

	def test_without_a_console_the_provisioning_step_does_nothing_and_succeeds(self):
		with mock.patch.object(console, "console_site", return_value=None):
			out = self.run_cli("register-client", "alpha", "--if-console")
		self.assertIn("not set up", out)
		self.assertEqual(self.calls, [])
		with mock.patch.object(console, "console_site", return_value=None), self.assertRaises(SystemExit):
			self.run_cli("register-client", "alpha")

	def test_removing_an_operator_disables_them_and_ends_their_sessions_on_every_active_site(self):
		self.run_cli("operator-remove", "op@flexsourceltd.com", "--reason", "left the company")
		calls = self.bench_calls()
		self.assertEqual(calls[0][:2], ("master.admin.flexsource.internal", "estate_ops.sso.remove_operator"))
		revokes = [(c[0], c[2]) for c in calls[1:]]
		self.assertEqual(revokes, [("alpha.example.com", {"email": "op@flexsourceltd.com", "reason": "left the company"}),
		                           ("beta.example.com", {"email": "op@flexsourceltd.com", "reason": "left the company"})])
		self.assertTrue(all(c[1] == "estate_ops.sso.revoke_operator" for c in calls[1:]))

	def test_a_reason_is_required_to_revoke_or_remove(self):
		for argv in (("revoke", "a@b.com", "--reason", " "), ("operator-remove", "a@b.com", "--reason", "x")):
			with self.subTest(argv=argv), self.assertRaises(SystemExit):
				self.run_cli(*argv)
		self.assertEqual(self.calls, [])

	def test_the_secret_bearing_commands_print_only_what_the_site_returns(self):
		with mock.patch.object(console, "bench", return_value="otpauth://totp/x?secret=ABC\n"):
			self.assertEqual(self.run_cli("operator-2fa", "a@b.com").strip(), "otpauth://totp/x?secret=ABC")


class TestRegistry(unittest.TestCase):
	def test_the_console_has_an_admin_name_and_no_public_one(self):
		admin = registry.admin_site_map(TENANTS, "billing-main", console_site="master.admin.flexsource.internal")
		self.assertIn("master.admin.flexsource.internal\tmaster.admin.flexsource.internal;", admin)
		tenants = {k: dict(v, extra_domains=[]) for k, v in TENANTS.items()}
		self.assertNotIn("master", registry.site_map(tenants, "billing-main"))  # never on the public frontend

	def test_the_real_platform_file_names_the_console(self):
		self.assertEqual(registry.load_platform()["console"]["site_name"], "master.admin.flexsource.internal")


if __name__ == "__main__":
	unittest.main()


class TestHooksCredential(Base):
	def test_the_console_gets_its_own_credential_once_and_it_is_never_shown(self):
		out = self.run_cli("hooks-credential")
		hooks_file = self.tmp / "secrets/hooks/sites/master.admin.flexsource.internal.token"
		site_file = self.tmp / "secrets/sites/master.admin.flexsource.internal.hooks-token"
		token = hooks_file.read_text()
		self.assertEqual((len(token), stat.S_IMODE(hooks_file.stat().st_mode)), (64, 0o600))
		self.assertEqual(site_file.read_text(), token)  # the backend's copy is the same token
		self.assertNotIn(token, out)
		self.assertIn(("master.admin.flexsource.internal", "estate_ops.payments.hooks_client.install_token", None), self.bench_calls())
		self.run_cli("hooks-credential")  # again: kept, not changed
		self.assertEqual(hooks_file.read_text(), token)

	def test_rotating_makes_a_new_one(self):
		self.run_cli("hooks-credential")
		hooks_file = self.tmp / "secrets/hooks/sites/master.admin.flexsource.internal.token"
		old = hooks_file.read_text()
		out = self.run_cli("hooks-credential", "--rotate")
		self.assertNotEqual(hooks_file.read_text(), old)
		self.assertIn("rotated", out)
