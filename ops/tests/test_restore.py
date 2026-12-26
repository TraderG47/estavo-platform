"""The restore commands (ops/restore.py; runbook sections 5 and 6): what they refuse, the order of what they run, and that nothing
secret is ever passed on a command line. A fake `stack` records every call; no container is touched."""
import io
import json
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import backup  # noqa: E402
import restore  # noqa: E402

SITE = "alpha.example.com"
TENANTS = {"alpha": {"id": "alpha", "site_name": SITE, "bench": "billing-main", "status": "active", "backup": {"r2_prefix": "alpha"}}}


def make_tar(path: pathlib.Path, names=("20261226-010101-alpha.example.com-database.sql.gz", "20261226-010101-alpha.example.com-files.tgz",
                                          "20261226-010101-alpha.example.com-private-files.tgz", "20261226-010101-alpha.example.com-site_config_backup.json")):
	with tarfile.open(path, "w") as t:
		for n in names:
			data = b"x"
			info = tarfile.TarInfo(n)
			info.size = len(data)
			t.addfile(info, io.BytesIO(data))
	return path


class Base(unittest.TestCase):
	def setUp(self):
		self.tmp = pathlib.Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.tmp)
		self.calls, self.inputs = [], []
		self.frozen, self.scratch_exists = True, False
		for target, value in (("STACK", self.tmp), ("BACKUPS", self.tmp / "backups"), ("LOG", self.tmp / "backups/log.jsonl")):
			p = mock.patch.object(backup, target, value)
			p.start()
			self.addCleanup(p.stop)
		for p in (mock.patch.object(backup.registry, "load", return_value=TENANTS), mock.patch.object(backup, "console_site", return_value=None)):
			p.start()
			self.addCleanup(p.stop)
		p = mock.patch.object(backup, "stack", side_effect=self.fake_stack)
		p.start()
		self.addCleanup(p.stop)
		p = mock.patch.object(backup, "run_one", side_effect=lambda *a, **k: self.calls.append(("run_one", a, k)) or {})
		p.start()
		self.addCleanup(p.stop)

	def fake_stack(self, *args, **kw):
		self.calls.append(args)
		if kw.get("input"):
			self.inputs.append(kw["input"])
		out = ""
		if args[:3] == ("exec", "-T", "backend") and "-c" in args and args[3].endswith("python"):
			out = "1" if self.frozen else "0"
		if args[:4] == ("exec", "-T", "backend", "test"):
			return subprocess.CompletedProcess(args, 0 if self.scratch_exists else 1, "", "")
		return subprocess.CompletedProcess(args, 0, out, "")

	def commands(self):
		return [" ".join(c) for c in self.calls if c and isinstance(c[0], str) and c[0] == "exec"]


class TestMaintenance(Base):
	def test_on_and_off_are_checked_against_the_site(self):
		self.frozen = True
		restore.maintenance("alpha", "on")
		self.assertTrue(any("set-maintenance-mode on" in c for c in self.commands()))
		self.frozen = True
		with self.assertRaises(SystemExit):  # asked off, the site still reports frozen
			restore.maintenance("alpha", "off")

	def test_an_unknown_state_or_tenant_is_refused(self):
		with self.assertRaises(SystemExit):
			restore.maintenance("alpha", "maybe")
		with self.assertRaises(SystemExit):
			restore.maintenance("nobody", "on")


class TestTheArchive(Base):
	def test_a_complete_archive_is_read(self):
		parts = restore.inspect_tar(make_tar(self.tmp / "r.tar"))
		self.assertTrue(parts["db"].endswith("-database.sql.gz") and parts["conf"].endswith("site_config_backup.json"))
		self.assertTrue(parts["files"].endswith("-files.tgz") and parts["private"].endswith("-private-files.tgz"))

	def test_files_are_optional_the_dump_and_config_are_not(self):
		parts = restore.inspect_tar(make_tar(self.tmp / "r.tar", ("a-database.sql.gz", "a-site_config_backup.json")))
		self.assertIsNone(parts["files"])
		for names in (("a-site_config_backup.json",), ("a-database.sql.gz",), ()):
			with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
				restore.inspect_tar(make_tar(self.tmp / "bad.tar", names))

	def test_an_unsafe_archive_is_refused(self):
		for name in ("../escape-database.sql.gz", "/abs-database.sql.gz", "dir/inside-database.sql.gz"):
			with self.subTest(name=name), self.assertRaises(SystemExit), mock.patch("sys.stderr"):
				restore.inspect_tar(make_tar(self.tmp / "bad.tar", (name, "a-site_config_backup.json")))

	def test_a_file_that_is_not_a_tar_is_refused_with_a_hint(self):
		(self.tmp / "enc.tar").write_bytes(b"age-encryption.org/v1\n-> X25519 xx\n")
		with self.assertRaises(SystemExit), mock.patch("sys.stderr") as err:
			restore.inspect_tar(self.tmp / "enc.tar")
		self.assertIn("decrypted", "".join(c.args[0] for c in err.write.call_args_list))


class TestScenarioA(Base):
	def run_restore(self, **kw):
		args = dict(tid="alpha", tar=str(make_tar(self.tmp / "r.tar")), confirm_site=SITE, snapshot=True)
		args.update(kw)
		with mock.patch("sys.stdout", io.StringIO()):
			restore.restore(**args)

	def test_it_refuses_a_wrong_site_name_or_a_site_that_is_not_frozen(self):
		with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
			self.run_restore(confirm_site="beta.example.com")
		self.frozen = False
		with self.assertRaises(SystemExit), mock.patch("sys.stderr") as err:
			self.run_restore()
		self.assertIn("maintenance", "".join(c.args[0] for c in err.write.call_args_list))
		self.assertFalse([c for c in self.commands() if " restore " in c])  # nothing was restored

	def test_the_order_snapshot_unpack_restore_key_migrate_cleanup(self):
		self.run_restore()
		cmds = self.commands()
		run_one = [c for c in self.calls if c and c[0] == "run_one"]
		self.assertEqual(run_one[0][2].get("label"), "pre-restore")
		order = [next(i for i, c in enumerate(cmds) if needle in c) for needle in ("tar -C", "bench --site alpha.example.com restore", "python - alpha.example.com", "migrate", "rm -rf")]
		self.assertEqual(order, sorted(order))
		restore_cmd = next(c for c in cmds if " restore " in c and "bench --site" in c)
		for part in ("-database.sql.gz", "--with-public-files", "--with-private-files", "--force", "--non-interactive"):
			self.assertIn(part, restore_cmd)

	def test_the_database_password_and_the_encryption_key_are_never_on_a_command_line(self):
		self.run_restore()
		everything = "\n".join(self.commands())
		self.assertIn('"$(cat /run/secrets/db_root_password)"', everything)  # read inside the container
		self.assertNotIn("encryption_key", everything)
		self.assertNotIn("--encryption-key", everything)
		self.assertTrue(self.inputs and "encryption_key" in self.inputs[0])  # the script reads it from the backup's own file, inside the container

	def test_no_snapshot_skips_the_copy(self):
		self.run_restore(snapshot=False)
		self.assertFalse([c for c in self.calls if c and c[0] == "run_one"])


class TestScenarioB(Base):
	def test_the_scratch_site_cannot_send_anything_and_gets_no_key(self):
		with mock.patch("sys.stdout", io.StringIO()):
			restore.restore_scratch("alpha", str(make_tar(self.tmp / "r.tar")))
		cmds = self.commands()
		new_site = next(i for i, c in enumerate(cmds) if "new-site alpha-scratch.estavo.invalid" in c)
		guards = [i for i, c in enumerate(cmds) if "set-config" in c and "alpha-scratch.estavo.invalid" in c]
		restore_i = next(i for i, c in enumerate(cmds) if "alpha-scratch.estavo.invalid restore" in c)
		self.assertTrue(new_site < min(guards) < restore_i)  # the guards are on before any data arrives
		joined = " ".join(cmds)
		for key in ("pause_scheduler", "mute_emails"):
			self.assertIn(key, joined)
		self.assertFalse(self.inputs)  # the backup's encryption key is never put back: its stored passwords stay unreadable
		self.assertNotIn(SITE + " restore", joined)  # never the live site
		self.assertNotIn("site_config_backup.json python", joined)

	def test_an_existing_scratch_is_refused(self):
		self.scratch_exists = True
		with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
			restore.restore_scratch("alpha", str(make_tar(self.tmp / "r.tar")))
		self.assertFalse([c for c in self.commands() if "new-site" in c])

	def test_drop_scratch_drops_only_the_scratch_name(self):
		self.scratch_exists = True
		with mock.patch("sys.stdout", io.StringIO()):
			restore.drop_scratch("alpha")
		drops = [c for c in self.commands() if "drop-site" in c]
		self.assertEqual(len(drops), 1)
		self.assertIn("drop-site alpha-scratch.estavo.invalid ", drops[0])
		self.assertNotIn(SITE + " ", drops[0])

	def test_drop_scratch_has_nothing_to_drop_and_refuses_unknown_tenants(self):
		with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
			restore.drop_scratch("alpha")  # does not exist
		with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
			restore.drop_scratch("nobody")

	def test_only_the_exact_scratch_form_matches(self):
		self.assertTrue(restore.SCRATCH_NAME.match("alpha-scratch.estavo.invalid"))
		for name in (SITE, "alpha.estavo.invalid", "alpha-scratch.example.com", "alpha-scratch.estavo.invalid.evil.com", "-scratch.estavo.invalid"):
			self.assertFalse(restore.SCRATCH_NAME.match(name), name)


class TestTheLedger(Base):
	def ledger(self, path: pathlib.Path, rows=3):
		con = sqlite3.connect(path)
		con.executescript("create table wallet_entries (id integer primary key, at real, client text);"
		                  "create table invoice_numbers (year integer, serial integer);create table receipts (year integer, serial integer);")
		con.executemany("insert into wallet_entries (at, client) values (?, 'a')", [(time.time(),)] * rows)
		con.executemany("insert into invoice_numbers values (2026, ?)", [(i,) for i in (1, 2, 7)])
		con.execute("insert into receipts values (2026, 4)")
		con.commit()
		con.close()
		return path

	def ledger_tar(self, with_ledger=True):
		src = self.ledger(self.tmp / "ledger.sqlite")
		out = self.tmp / "ledger.tar"
		with tarfile.open(out, "w") as t:
			if with_ledger:
				t.add(src, arcname="./ledger.sqlite")
			else:
				t.add(src, arcname="./other.sqlite")
		return out

	def test_a_check_reports_integrity_and_the_highest_numbers_and_changes_nothing(self):
		out = io.StringIO()
		with mock.patch("sys.stdout", out), mock.patch.object(restore, "docker_run") as docker:
			restore.restore_hooks(str(self.ledger_tar()))
		info = json.loads(out.getvalue().split("\nnothing changed")[0])
		self.assertEqual((info["integrity"], info["rows"]["wallet_entries"], info["highest_numbers"]), ("ok", 3, {"FLX-2026": 7, "RCT-2026": 4}))
		docker.assert_not_called()  # no volume was touched
		self.assertFalse(self.calls)  # no service was stopped

	def test_a_file_that_is_not_a_ledger_backup_is_refused(self):
		with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
			restore.restore_hooks(str(self.ledger_tar(with_ledger=False)))

	def test_replace_needs_the_host_a_reason_and_well_formed_floors(self):
		tar = str(self.ledger_tar())
		for kw in (dict(confirm_host="elsewhere", reason="drill"), dict(confirm_host="billing-main", reason=""),
		           dict(confirm_host="billing-main", reason="drill", floors=["FLX-2026-7"]), dict(confirm_host="billing-main", reason="drill", floors=["XYZ-2026:7"])):
			with self.subTest(kw=kw), self.assertRaises(SystemExit), mock.patch("sys.stderr"), mock.patch("sys.stdout", io.StringIO()), \
					mock.patch.object(backup, "env", return_value={"ESTAVO_BENCH": "billing-main"}):
				restore.restore_hooks(tar, replace=True, **kw)

	def test_replace_on_a_throwaway_volume_does_not_stop_the_live_services(self):
		tar = str(self.ledger_tar())
		docker = []

		def fake_run(args):
			docker.append(args)
			return subprocess.CompletedProcess(args, 0, "", "")
		with mock.patch("sys.stdout", io.StringIO()), mock.patch.object(restore, "docker_run", side_effect=fake_run), \
				mock.patch.object(backup, "env", return_value={"ESTAVO_BENCH": "billing-main"}):
			restore.restore_hooks(tar, replace=True, confirm_host="billing-main", floors=["FLX-2026:9"], volume="drill-volume", reason="drill")
		self.assertFalse([c for c in self.calls if c[0] == "stop"])
		moves = " ".join(next(c for c in docker if "sh" in c))
		self.assertIn("pre-restore", moves)  # the old ledger is kept beside the new one
		self.assertTrue(any("set_number_floor('FLX', 2026, 9" in " ".join(c) for c in docker))

	def test_replace_on_the_live_volume_stops_and_restarts_hooks(self):
		tar = str(self.ledger_tar())
		with mock.patch("sys.stdout", io.StringIO()), mock.patch.object(restore, "docker_run", return_value=subprocess.CompletedProcess([], 0, "", "")), \
				mock.patch.object(backup, "env", return_value={"ESTAVO_BENCH": "billing-main"}):
			restore.restore_hooks(tar, replace=True, confirm_host="billing-main", reason="drill")
		kinds = [c[0] for c in self.calls]
		self.assertEqual((kinds[0], kinds[-1]), ("stop", "up"))


class TestLabelsAndPruning(Base):
	def test_a_labelled_copy_is_found_in_order_and_never_pruned(self):
		d = backup.BACKUPS / "alpha"
		d.mkdir(parents=True)
		names = [f"alpha.example.com-2026120{i}-010101.tar.age" for i in range(1, 6)] + ["alpha.example.com-20261206-010101-pre-restore.tar.age"]
		for n in names:
			(d / n).write_bytes(b"x")
			(d / (n + ".sha256")).write_text("x")
		self.assertEqual(backup.backups_of("alpha")[0].name, "alpha.example.com-20261206-010101-pre-restore.tar.age")
		backup.prune("alpha", 2)
		left = sorted(p.name for p in d.glob("*.tar.age"))
		self.assertEqual(len(left), 3)  # the two newest ordinary copies and the labelled one
		self.assertIn("alpha.example.com-20261206-010101-pre-restore.tar.age", left)

	def test_a_label_is_checked(self):
		with mock.patch.object(backup, "run_one", wraps=None):
			pass
		self.assertTrue(backup.STAMP.search("x-20261206-010101-pre-restore.tar.age").group(2) == "pre-restore")
		self.assertIsNone(backup.STAMP.search("x-20261206-010101.tar.age").group(2))


if __name__ == "__main__":
	unittest.main()
