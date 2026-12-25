"""ops/license.py backup-keys (Gabriel, 24 Dec): the licence and Master link keys, encrypted to the backup key, on stdout only."""
import io
import pathlib
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
import backup  # noqa: E402
import license as lic  # noqa: E402


class TestBackupKeys(unittest.TestCase):
	def setUp(self):
		self.tmp = pathlib.Path(tempfile.mkdtemp())
		(self.tmp / "licence").mkdir()
		(self.tmp / "master").mkdir()
		(self.tmp / "licence" / "estavo-2026-1.key").write_bytes(b"LICENCE-KEY-BYTES")
		(self.tmp / "master" / "master.key").write_bytes(b"MASTER-KEY-BYTES")

	def test_the_archive_holds_both_directories(self):
		data = lic.key_archive({"licence": self.tmp / "licence", "master": self.tmp / "master"})
		with tarfile.open(fileobj=io.BytesIO(data)) as tar:
			self.assertEqual(sorted(tar.getnames()), ["licence/estavo-2026-1.key", "master/master.key"])
			self.assertEqual(tar.extractfile("licence/estavo-2026-1.key").read(), b"LICENCE-KEY-BYTES")

	def test_a_missing_directory_is_skipped(self):
		data = lic.key_archive({"licence": self.tmp / "licence", "master": self.tmp / "nope"})
		with tarfile.open(fileobj=io.BytesIO(data)) as tar:
			self.assertEqual(tar.getnames(), ["licence/estavo-2026-1.key"])

	def test_refuses_to_write_to_a_terminal(self):
		with patch.object(lic.sys, "stdout", MagicMock(isatty=lambda: True)), self.assertRaises(SystemExit):
			lic.backup_keys(None)

	def test_output_is_only_the_age_ciphertext(self):
		out = io.BytesIO()
		stdout = MagicMock(isatty=lambda: False, buffer=out)
		fake = MagicMock(returncode=0, stdout=backup.AGE_HEADER + b"CIPHERTEXT")
		with patch.object(lic, "KEY_DIR", self.tmp / "licence"), patch.object(lic, "MASTER_KEY_DIR", self.tmp / "master"), \
				patch.object(backup, "age_bin", return_value="age"), patch.object(backup, "recipients", return_value=["age1x"]), \
				patch.object(lic.subprocess, "run", return_value=fake) as run, patch.object(lic.sys, "stdout", stdout):
			lic.backup_keys(None)
		self.assertEqual(out.getvalue(), backup.AGE_HEADER + b"CIPHERTEXT")
		self.assertIn(b"LICENCE-KEY-BYTES", run.call_args.kwargs["input"])  # the plain archive goes to age's stdin only
		self.assertNotIn(b"KEY-BYTES", out.getvalue())

	def test_a_failed_encryption_writes_nothing(self):
		out = io.BytesIO()
		stdout = MagicMock(isatty=lambda: False, buffer=out)
		with patch.object(lic, "KEY_DIR", self.tmp / "licence"), patch.object(lic, "MASTER_KEY_DIR", self.tmp / "master"), \
				patch.object(backup, "age_bin", return_value="age"), patch.object(backup, "recipients", return_value=["age1x"]), \
				patch.object(lic.subprocess, "run", return_value=MagicMock(returncode=1, stdout=b"")), patch.object(lic.sys, "stdout", stdout), \
				self.assertRaises(SystemExit):
			lic.backup_keys(None)
		self.assertEqual(out.getvalue(), b"")


if __name__ == "__main__":
	unittest.main()


class TestLicenceLiteral(unittest.TestCase):
	def test_a_licence_with_nulls_and_booleans_is_a_python_literal(self):
		import ast
		doc = {"plan": "flow", "terms": {"maintenance_paid_until": None, "flag": True, "n": 1.5}, "list": [None, "a"]}
		self.assertEqual(ast.literal_eval(lic.licence_literal(doc)), doc)
