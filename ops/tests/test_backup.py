"""ops/backup.py without the stack: age encryption to Flexsource's public key, integrity checks, the off-server restore
test, pruning (the container steps are exercised on the host)."""
import io
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import backup  # noqa: E402  (ops/backup.py)

REAL_TENANT = backup.tenant  # the class below stubs backup.tenant in setUp


def have_age():
	try:
		backup.age_bin()
		return True
	except SystemExit:
		return False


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

	def keypair(self):
		"""A throwaway identity, as Gabriel makes on his Mac; returns (identity file, public key)."""
		keygen = str(pathlib.Path(backup.age_bin()).with_name("age-keygen"))
		ident = self.tmp / "identity.txt"
		subprocess.run([keygen, "-o", str(ident)], check=True, capture_output=True)
		pub = subprocess.run([keygen, "-y", str(ident)], check=True, capture_output=True, text=True).stdout.strip()
		return ident, pub

	def platform(self, text):
		p = self.tmp / "platform.yaml"
		p.write_text(text)
		return p

	def test_recipients_come_from_platform_yaml_and_must_be_age_public_keys(self):
		good = "age1" + "q" * 58
		self.assertEqual(backup.recipients(self.platform(f"backup:\n  age_recipients: [{good}]\n")), [good])
		with self.assertRaises(SystemExit) as cm:
			backup.recipients(self.platform("reserved_domains: []\n"))
		self.assertIn("no backup recipient", str(cm.exception))
		for bad in ("AGE-SECRET-KEY-1QQQQ", "age1short", "ssh-ed25519 AAAA"):
			with self.subTest(bad=bad), self.assertRaises(SystemExit):
				backup.recipients(self.platform(f"backup:\n  age_recipients: ['{bad}']\n"))

	@unittest.skipUnless(have_age(), "age not installed")
	def test_only_the_private_key_reads_a_backup(self):
		ident, pub = self.keypair()
		plain = b"database dump " * 400
		enc = subprocess.run([backup.age_bin(), "-e", "-r", pub], input=plain, capture_output=True, check=True).stdout
		self.assertTrue(enc.startswith(backup.AGE_HEADER))
		self.assertNotIn(b"database dump", enc)
		self.assertEqual(subprocess.run([backup.age_bin(), "-d", "-i", str(ident)], input=enc, capture_output=True).stdout, plain)
		other = self.tmp / "other.txt"
		subprocess.run([str(pathlib.Path(backup.age_bin()).with_name("age-keygen")), "-o", str(other)], check=True, capture_output=True)
		self.assertNotEqual(subprocess.run([backup.age_bin(), "-d", "-i", str(other)], input=enc, capture_output=True).returncode, 0)

	def write_backup(self, data: bytes, name="x.example-20261219-013000.tar.age"):
		folder = backup.BACKUPS / "t1"
		folder.mkdir(parents=True, exist_ok=True)
		path = folder / name
		path.write_bytes(data)
		import hashlib
		path.with_suffix(path.suffix + ".sha256").write_text(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
		return path

	def test_the_server_checks_integrity_without_decrypting(self):
		good = self.write_backup(backup.AGE_HEADER + b"-> X25519 abc\nxyz\n--- mac\n" + b"\0" * 64)
		backup.verify("t1", str(good))  # integrity only: passes, nothing decrypted
		good.write_bytes(good.read_bytes() + b"tampered")
		with self.assertRaises(SystemExit) as cm:
			backup.verify("t1", str(good))
		self.assertIn("SHA-256 does not match", str(cm.exception))
		plain = self.write_backup(b"not age at all", "x.example-20261219-020000.tar.age")
		with self.assertRaises(SystemExit) as cm:
			backup.verify("t1", str(plain))
		self.assertIn("not an age file", str(cm.exception))

	def test_the_restore_test_reads_the_tar_decrypted_off_the_server(self):
		path = self.write_backup(backup.AGE_HEADER + b"-> X25519 abc\n")
		buf = io.BytesIO()
		with tarfile.open(fileobj=buf, mode="w") as tar:
			for name in ("x-database.sql.gz", "x-site_config_backup.json", "x-files.tgz"):
				info = tarfile.TarInfo(name)
				info.size = 1
				tar.addfile(info, io.BytesIO(b"x"))
		buf.seek(0)
		counts = {t: 1 for t in backup.COUNTED}
		with mock.patch.object(backup, "restore_counts", return_value=counts) as restored, \
				mock.patch.object(backup, "live_counts", return_value=counts):
			backup.verify("t1", str(path), decrypted=buf)
		restored.assert_called_once()
		with self.assertRaises(SystemExit) as cm:
			backup.verify("t1", str(path), decrypted=io.BytesIO(b"garbage"))
		self.assertIn("not a complete tar", str(cm.exception))

	def test_pruning_keeps_the_newest_and_only_our_files(self):
		folder = backup.BACKUPS / "t1"
		folder.mkdir(parents=True)
		for stamp, ext in (("20261201-010000", "enc"), ("20261202-010000", "age"), ("20261203-010000", "age")):
			(folder / f"x.example-{stamp}.tar.{ext}").write_bytes(b"x")
			(folder / f"x.example-{stamp}.tar.{ext}.sha256").write_text("d  f\n")
		(folder / "notes.txt").write_text("keep me")
		self.assertEqual(backup.prune("t1", 2), 1)
		self.assertEqual([p.name for p in backup.backups_of("t1")], ["x.example-20261203-010000.tar.age", "x.example-20261202-010000.tar.age"])
		self.assertFalse((folder / "x.example-20261201-010000.tar.enc.sha256").exists())
		self.assertTrue((folder / "notes.txt").exists())

	def test_the_console_site_is_backed_up_with_the_tenants(self):
		with mock.patch.object(backup.registry, "load_platform", return_value={"console": {"site_name": "master.admin.flexsource.internal"}}):
			self.assertEqual(REAL_TENANT("console")["site_name"], "master.admin.flexsource.internal")
			self.assertEqual(REAL_TENANT("console")["backup"]["r2_prefix"], "console")
			self.assertIn("console", backup.active_here())
		with mock.patch.object(backup.registry, "load_platform", return_value={}):
			self.assertNotIn("console", backup.active_here())  # no console configured: nothing to back up
			with self.assertRaises(SystemExit):
				REAL_TENANT("console")

	def test_the_hooks_ledger_is_in_every_nightly_run(self):
		with mock.patch.object(backup.registry, "load_platform", return_value={}):
			self.assertIn("hooks", backup.active_here())
		with mock.patch.object(backup, "run_hooks", return_value={"tenant": "hooks"}) as run_hooks:
			self.assertEqual(backup.run_one("hooks", upload=False, keep=3), {"tenant": "hooks"})
		run_hooks.assert_called_once_with(False, 3)

	def test_ledger_copy_uses_the_online_backup_and_the_integrity_check(self):
		import sqlite3, subprocess, sys
		src = self.tmp / "ledger.sqlite"
		db = sqlite3.connect(src)
		db.execute("create table wallet_entries (id integer primary key)")
		db.execute("insert into wallet_entries default values")
		db.commit()
		code = backup.LEDGER_COPY.replace("/data/ledger.sqlite", str(src))
		r = subprocess.run([sys.executable, "-c", code, str(self.tmp / "copy.sqlite")], capture_output=True, text=True)
		self.assertEqual((r.returncode, r.stdout.split()), (0, ["ok", "1"]))
		self.assertEqual(sqlite3.connect(self.tmp / "copy.sqlite").execute("select count(*) from wallet_entries").fetchone()[0], 1)

	def test_no_upload_without_credentials(self):
		with mock.patch.object(backup, "RCLONE_CONF", self.tmp / "missing.conf"):
			self.assertFalse(backup.upload_one(self.tmp / "f.tar.age", "x"))

	def test_no_private_key_material_in_the_repository_config(self):
		text = (pathlib.Path(backup.__file__).parent / "platform.yaml").read_text()
		self.assertNotIn("AGE-SECRET-KEY", text.upper())


if __name__ == "__main__":
	unittest.main()
