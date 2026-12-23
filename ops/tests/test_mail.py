"""ops/mail.py: refuses without the credentials file or with a readable one, and never puts a value on a command line."""
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import mail  # noqa: E402


class Mail(unittest.TestCase):
	def setUp(self):
		self.tmp = pathlib.Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.tmp)
		(self.tmp / "secrets/sites").mkdir(parents=True)
		p = mock.patch.object(mail, "STACK", self.tmp)
		p.start()
		self.addCleanup(p.stop)

	def test_it_asks_for_the_file_and_for_mode_600(self):
		self.assertIn("does not exist", mail.mode_ok())
		f = self.tmp / "secrets/sites/smtp.env"
		f.write_text("SMTP_HOST=x\n")
		os.chmod(f, 0o644)
		self.assertIn("mode 600", mail.mode_ok())
		os.chmod(f, 0o600)
		self.assertIsNone(mail.mode_ok())

	def test_the_calls_carry_only_the_path_never_a_value(self):
		f = self.tmp / "secrets/sites/smtp.env"
		f.write_text("SMTP_KEY=very-secret-key-123\n")
		os.chmod(f, 0o600)
		seen = []
		with mock.patch.object(mail.subprocess, "run", side_effect=lambda cmd, **k: seen.append(cmd) or mock.Mock(returncode=0, stdout="{}", stderr="")), \
				mock.patch.object(mail, "sites", return_value=["a.example.com", "master.admin.flexsource.internal"]):
			mail.main(["apply"])
		self.assertEqual(len(seen), 2)
		for cmd in seen:
			self.assertNotIn("very-secret-key-123", " ".join(cmd))
			self.assertIn("/run/estavo-secrets/smtp.env", " ".join(cmd))

	def test_the_test_command_takes_a_role_and_an_optional_site(self):
		f = self.tmp / "secrets/sites/smtp.env"
		f.write_text("SMTP_KEY=k\n")
		os.chmod(f, 0o600)
		seen = []
		with mock.patch.object(mail.subprocess, "run", side_effect=lambda cmd, **k: seen.append(cmd) or mock.Mock(returncode=0, stdout="{}", stderr="")), \
				mock.patch.object(mail, "sites", return_value=["a.example.com"]):
			mail.main(["test", "me@example.com"])
			mail.main(["test", "me@example.com", "billing"])
			mail.main(["test", "me@example.com", "alerts", "b.example.com"])
		kw = [__import__("json").loads(c[-1]) for c in seen]
		self.assertEqual([k["role"] for k in kw], ["noreply", "billing", "alerts"])
		self.assertEqual([c[c.index("--site") + 1] for c in seen], ["a.example.com", "a.example.com", "b.example.com"])

	def test_the_console_is_among_the_sites(self):
		with mock.patch.object(mail.registry, "load", return_value={"t": {"bench": "billing-main", "site_name": "t.example.com", "status": "active"}}), \
				mock.patch.object(mail.registry, "load_platform", return_value={"console": {"site_name": "master.admin.flexsource.internal"}}):
			self.assertEqual(mail.sites(), ["t.example.com", "master.admin.flexsource.internal"])


if __name__ == "__main__":
	unittest.main()
