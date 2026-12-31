"""ops/rotate_logs.sh: the ordinary logs are kept at least 90 days; the audit log is never deleted or truncated, only renamed to a compressed copy by size."""
import gzip
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "ops" / "rotate_logs.sh"
HAVE = shutil.which("logrotate") or pathlib.Path("/usr/sbin/logrotate").exists()


@unittest.skipUnless(HAVE, "logrotate is not installed here")
class TestRotation(unittest.TestCase):
	def setUp(self):
		self.d = tempfile.TemporaryDirectory()
		self.addCleanup(self.d.cleanup)
		self.stack = pathlib.Path(self.d.name)
		(self.stack / "run").mkdir()
		(self.stack / "backups").mkdir()
		self.logs = {"run/runner.log": "runner line\n", "check-stack-retries.log": "retry line\n", "backups/cron.log": "cron line\n", "backups/renew-paid.log": "renew line\n", "backups/admin-cert.log": "cert line\n"}
		for name, text in self.logs.items():
			(self.stack / name).write_text(text)
		self.audit = self.stack / "master-actions.jsonl"
		self.audit.write_text('{"action": "backup_run", "n": 1}\n{"action": "platform_setting", "n": 2}\n')
		os.chmod(self.audit, 0o600)

	def run_script(self, *args):
		return subprocess.run(["bash", str(SCRIPT), *args], env={**os.environ, "ESTAVO_STACK": str(self.stack)}, capture_output=True, text=True)

	def conf(self):
		self.run_script("--dry-run")
		return (self.stack / "logrotate.conf").read_text()

	def test_the_ordinary_logs_keep_at_least_90_days(self):
		text = self.conf()
		block = text.split("master-actions.jsonl")[0]
		self.assertIn("weekly", block)
		rotate = int(next(l.split()[1] for l in block.splitlines() if l.strip().startswith("rotate")))
		self.assertGreaterEqual(rotate * 7, 90)
		for name in ("runner.log", "check-stack-retries.log", "cron.log", "renew-paid.log"):
			self.assertIn(name, block)

	def test_the_audit_log_is_rotated_by_size_only_and_never_deleted_or_truncated(self):
		audit = self.conf().split("master-actions.jsonl")[1]
		self.assertIn("size 100M", audit)
		self.assertNotIn("copytruncate", audit)  # a rename, so no line is ever lost in a truncate
		self.assertNotIn("weekly", audit)
		self.assertGreaterEqual(int(next(l.split()[1] for l in audit.splitlines() if l.strip().startswith("rotate"))), 1000)  # everything is kept
		self.assertNotIn("maxage", audit)
		self.assertIn("compress", audit)

	def test_a_forced_rotation_keeps_every_line_of_every_log(self):
		before = self.audit.read_text()
		r = self.run_script("--force")
		self.assertEqual(r.returncode, 0, r.stderr)
		kept = sorted(p.name for p in self.stack.glob("master-actions.jsonl-*"))
		self.assertEqual(len(kept), 1)
		rotated = self.stack / kept[0]
		text = gzip.open(rotated, "rt").read() if rotated.suffix == ".gz" else rotated.read_text()
		self.assertEqual(text, before)  # all of it, untouched
		self.assertTrue(self.audit.exists())  # a new file took its place at once
		self.assertEqual(oct(self.audit.stat().st_mode & 0o777), "0o600")
		for name, line in self.logs.items():
			copies = [p for p in (self.stack / name).parent.glob(pathlib.Path(name).name + "-*")]
			self.assertEqual(len(copies), 1, name)
			self.assertEqual((gzip.open(copies[0], "rt").read() if copies[0].suffix == ".gz" else copies[0].read_text()), line)

	def test_a_missing_or_empty_log_is_no_error(self):
		(self.stack / "check-stack-retries.log").unlink()
		self.audit.write_text("")
		self.assertEqual(self.run_script().returncode, 0)

	def test_the_script_never_deletes_in_its_own_commands(self):
		text = SCRIPT.read_text()
		for bad in ("rm ", "shred", "unlink", "> \"$STACK/master", ">> \"$STACK/master"):
			self.assertNotIn(bad, text)


if __name__ == "__main__":
	unittest.main()
