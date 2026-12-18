"""ops/backup.py without the stack: keys, encryption, pruning (the container steps are exercised on the host)."""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import backup  # noqa: E402  (ops/backup.py)


class Backup(unittest.TestCase):
	def setUp(self):
		self.tmp = pathlib.Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.tmp, True)
		for name, value in (("KEYS", self.tmp / "keys"), ("BACKUPS", self.tmp / "backups"), ("LOG", self.tmp / "backups" / "log.jsonl")):
			patcher = mock.patch.object(backup, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)
		patcher = mock.patch.object(backup, "tenant", return_value={"site_name": "x.example", "backup": {"r2_prefix": "x"}})
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_a_key_is_private_and_never_replaced(self):
		backup.keygen("t1")
		path = backup.key_path("t1")
		self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
		self.assertEqual(oct(backup.KEYS.stat().st_mode & 0o777), "0o700")
		before = path.read_text()
		with self.assertRaises(SystemExit):
			backup.keygen("t1")
		self.assertEqual(path.read_text(), before)

	def test_encryption_round_trip_and_a_wrong_key_fails(self):
		backup.keygen("t1")
		backup.keygen("t2")
		plain = os.urandom(4096)
		enc = subprocess.run(backup.OPENSSL + ["-pass", f"file:{backup.key_path('t1')}"], input=plain, capture_output=True).stdout
		self.assertNotIn(plain[:64], enc)
		dec = subprocess.run(backup.OPENSSL + ["-d", "-pass", f"file:{backup.key_path('t1')}"], input=enc, capture_output=True)
		self.assertEqual(dec.stdout, plain)
		wrong = subprocess.run(backup.OPENSSL + ["-d", "-pass", f"file:{backup.key_path('t2')}"], input=enc, capture_output=True)
		self.assertTrue(wrong.returncode != 0 or wrong.stdout != plain)  # another tenant's key never reads it

	def test_pruning_keeps_the_newest_and_only_our_files(self):
		folder = backup.BACKUPS / "t1"
		folder.mkdir(parents=True)
		for stamp in ("20261201-010000", "20261202-010000", "20261203-010000"):
			(folder / f"x.example-{stamp}.tar.enc").write_bytes(b"x")
			(folder / f"x.example-{stamp}.tar.enc.sha256").write_text("d  f\n")
		(folder / "notes.txt").write_text("keep me")
		self.assertEqual(backup.prune("t1", 2), 1)
		self.assertEqual([p.name for p in backup.backups_of("t1")], ["x.example-20261203-010000.tar.enc", "x.example-20261202-010000.tar.enc"])
		self.assertFalse((folder / "x.example-20261201-010000.tar.enc.sha256").exists())
		self.assertTrue((folder / "notes.txt").exists())

	def test_no_upload_without_credentials(self):
		with mock.patch.object(backup, "RCLONE_CONF", self.tmp / "missing.conf"):
			self.assertFalse(backup.upload_one(self.tmp / "f.tar.enc", "x"))


if __name__ == "__main__":
	unittest.main()
