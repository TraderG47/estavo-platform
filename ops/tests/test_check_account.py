"""The automated checks sign in as a staging-only check account and never use a Master link (a Master link mails alerts@ at every use)."""
import contextlib
import io
import os
import pathlib
import re
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "ops"))
import tenant  # noqa: E402

STAGING = {"id": "acc", "site_name": "acc.example.test", "staging": True}
CUSTOMER = {"id": "real", "site_name": "real.example.test", "staging": False}


class TestTheCheckAccountCommand(unittest.TestCase):
	def run_it(self, t, rotate=False, rc=0, folder=None):
		self.calls = []

		def runner(cmd, **kw):
			self.calls.append((cmd, kw))
			return SimpleNamespace(returncode=rc, stdout="", stderr="boom" if rc else "")

		out, err = io.StringIO(), io.StringIO()
		with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
			try:
				tenant.check_account(t, rotate, checks_dir=folder, runner=runner)
				code = 0
			except SystemExit as e:
				code = e.code
		return code, out.getvalue(), err.getvalue()

	def test_a_customer_tenant_is_refused_and_nothing_is_run_or_written(self):
		with tempfile.TemporaryDirectory() as d:
			code, _out, err = self.run_it(CUSTOMER, folder=pathlib.Path(d))
			self.assertNotEqual(code, 0)
			self.assertIn("staging", err)
			self.assertEqual(self.calls, [])
			self.assertEqual(list(pathlib.Path(d).iterdir()), [])

	def test_the_password_goes_to_the_site_on_standard_input_never_on_the_command_line_or_the_screen(self):
		with tempfile.TemporaryDirectory() as d:
			code, out, err = self.run_it(STAGING, folder=pathlib.Path(d))
			self.assertEqual(code, 0)
			cmd, kw = self.calls[0]
			password = pathlib.Path(d, "acc.example.test.check").read_text()
			self.assertGreaterEqual(len(password), 32)
			self.assertEqual(kw["input"], password)
			self.assertNotIn(password, " ".join(cmd))
			self.assertNotIn(password, out + err)
			self.assertEqual(stat.S_IMODE(os.stat(pathlib.Path(d, "acc.example.test.check")).st_mode), 0o600)
			self.assertIn("estate_ops.check_account.set_password", cmd)

	def test_running_it_again_keeps_the_password_and_rotate_changes_it(self):
		with tempfile.TemporaryDirectory() as d:
			f = pathlib.Path(d, "acc.example.test.check")
			self.run_it(STAGING, folder=pathlib.Path(d))
			first = f.read_text()
			self.run_it(STAGING, folder=pathlib.Path(d))
			self.assertEqual(f.read_text(), first)
			self.run_it(STAGING, rotate=True, folder=pathlib.Path(d))
			self.assertNotEqual(f.read_text(), first)

	def test_a_site_that_refuses_leaves_no_password_file(self):
		with tempfile.TemporaryDirectory() as d:
			code, _out, _err = self.run_it(STAGING, rc=1, folder=pathlib.Path(d))
			self.assertNotEqual(code, 0)
			self.assertEqual(list(pathlib.Path(d).iterdir()), [])


class TestChecksNeverUseAMasterLink(unittest.TestCase):
	def test_no_automated_check_mints_or_opens_a_master_link(self):
		"""Master links are for people: each use alerts alerts@, with no exemption by reason or by source. The checks and the clickthrough must not call ops/master.py."""
		for name in ("check_stack.sh", "clickthrough.sh", "clickthrough.py", "stack.sh", "provision_tenant.sh", "migrate_all.sh", "backup.py"):
			path = REPO / "ops" / name
			if not path.exists():
				continue
			code = "\n".join(l for l in path.read_text().splitlines() if not l.lstrip().startswith("#"))
			self.assertIsNone(re.search(r"master\.py[\"']?\s+(open|link)\b", code), f"ops/{name} must not open a Master link")

	def test_nothing_suppresses_the_master_link_alert_by_reason_or_source(self):
		text = (REPO / "estate_ops/masterlink.py").read_text() + (REPO / "estate_ops/master.py").read_text()
		for word in ("check_stack", "clickthrough", "10.100.56.12", "suppress", "skip_alert", "no_alert"):
			self.assertNotIn(word, text, f"the Master link alert must not be suppressed ({word})")

	def test_the_check_scripts_use_the_check_account(self):
		self.assertIn("estavo-check@estavo.example", (REPO / "ops/check_stack.sh").read_text())
		self.assertIn("estavo-check@estavo.example", (REPO / "ops/clickthrough.py").read_text())
		self.assertIn("secrets/checks", (REPO / "ops/check_stack.sh").read_text())


class TestPageLinksCommand(unittest.TestCase):
	def run_it(self, t, out_path, seed=False, stdout="{\"links\": {\"pay link\": \"/p/SECRET-TOKEN\"}, \"missing\": []}"):
		calls = []

		def runner(site, method, kwargs):
			calls.append((site, method, kwargs))
			return "noise\n" + stdout

		out, err = io.StringIO(), io.StringIO()
		with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
			try:
				tenant.page_links(t, out_path, seed, runner=runner)
				code = 0
			except SystemExit as e:
				code = e.code
		return code, out.getvalue(), err.getvalue(), calls

	def test_a_customer_tenant_is_refused_and_nothing_is_run(self):
		with tempfile.TemporaryDirectory() as d:
			code, _out, err, calls = self.run_it(CUSTOMER, pathlib.Path(d) / "links.json")
			self.assertNotEqual(code, 0)
			self.assertEqual(calls, [])
			self.assertFalse((pathlib.Path(d) / "links.json").exists())

	def test_the_links_go_to_the_file_and_never_to_the_screen(self):
		with tempfile.TemporaryDirectory() as d:
			path = pathlib.Path(d) / "links.json"
			code, out, err, calls = self.run_it(STAGING, path, seed=True)
			self.assertEqual(code, 0)
			self.assertIn("SECRET-TOKEN", path.read_text())
			self.assertNotIn("SECRET-TOKEN", out + err)
			self.assertEqual(calls, [("acc.example.test", "estate_ops.demo_seed.page_links", {"seed": 1})])

	def test_the_clickthrough_opens_guest_pages_and_a_failure_fails_the_deploy(self):
		py = (REPO / "ops/clickthrough.py").read_text()
		for label in ("pay link", "notice link", "rent registration link", "rent review link", "renewal offer link", "quit notice link", "exit certificate link"):
			self.assertIn(label, py)
		self.assertIn('"public"', py)
		self.assertIn("bad_public", py)
		self.assertIn('rep.get("public")', (REPO / "ops/check_stack.sh").read_text())


if __name__ == "__main__":
	unittest.main()
