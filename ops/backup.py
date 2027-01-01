#!/usr/bin/env python3
"""Per-site backups of the ESTAVO tenants (spec section 11). Run on the ops host.

    ops/backup.py run <tenant>... | --all  back up each active tenant site of this bench, the console site (named `console`) and the hooks ledger (named `hooks`) [--no-upload] [--keep N]
    ops/backup.py list <tenant>            the local backups, newest first
    ops/backup.py restore <tenant> <restore.tar> --confirm-site SITE    restore a frozen tenant from a DECRYPTED backup (runbook, Scenario A)
    ops/backup.py restore-scratch <tenant> <restore.tar>                the backup in a throwaway site that sends nothing (Scenario B)
    ops/backup.py scratch-get <tenant> <doctype> [--name N]             read from the scratch site; drop-scratch <tenant> removes it
    ops/backup.py restore-hooks <ledger.tar> [--replace --confirm-host H --floor FLX-2027:N --reason R]   check or restore the ledger (Scenario C)
    ops/backup.py verify <tenant> [file]   integrity check on the server: SHA-256 and the age header
    ops/backup.py verify <tenant> [file] --decrypted -
                                           restore test of a backup decrypted OFF the server and piped in (the tar on
                                           stdin): check the archive, load the database into a throwaway MariaDB
                                           container and compare row counts with the live site

A backup is `bench --site <site> backup --with-files --compress` (database, public and private files, and the site's
site_config.json), streamed out of the container as one tar and encrypted with age to Flexsource's public key
(ops/platform.yaml backup.age_recipients), then kept in ~/estavo-stack/backups/<tenant>/<site>-<stamp>.tar.age with its
SHA-256. The private key never comes to the server, so the server can write backups but never read them. When
~/estavo-stack/secrets/rclone.conf exists and .env names ESTAVO_R2_BUCKET, the file is also copied to
r2:<bucket>/<r2_prefix>/ (the tenant's own prefix from the registry). Restoring one tenant never touches another.

A full restore test, from the Mac that holds the private key:
    ssh gabriel@10.100.56.12 'cat ~/estavo-stack/backups/<tenant>/<file>.tar.age' | age -d -i ~/.estavo/backup-age.key \\
      | ssh gabriel@10.100.56.12 'cd estavo && ops/backup.py verify <tenant> <file>.tar.age --decrypted -'
(Quote the remote commands, as shown: unquoted, your Mac expands the ~ to its own home. If your ~/.ssh/config has a Host alias for the server,
for example billing-main, you may use the alias instead of gabriel@10.100.56.12.)

Older backups (*.tar.enc, openssl under a per-tenant key in secrets/backup/) are still listed and verified while their
key exists.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import pathlib
import secrets
import subprocess
import sys
import tempfile
import shutil
import time

import yaml

REPO = pathlib.Path(__file__).resolve().parent.parent
STACK = pathlib.Path(os.environ.get("ESTAVO_STACK", pathlib.Path.home() / "estavo-stack"))
sys.path.insert(0, str(REPO / "ops"))
import registry  # noqa: E402

KEYS = STACK / "secrets" / "backup"
BACKUPS = STACK / "backups"
RCLONE_CONF = STACK / "secrets" / "rclone.conf"
LOG = BACKUPS / "backup-log.jsonl"
INSIDE = "/home/frappe/frappe-bench/sites/{site}/private/backups/estavo-{stamp}"
OPENSSL = ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-salt"]  # legacy *.tar.enc only
AGE_HEADER = b"age-encryption.org/v1\n"
AGE_RECIPIENT = re.compile(r"^age1[02-9ac-hj-np-z]{58}$")  # an X25519 public key, bech32


def age_bin() -> str:
	"""age from PATH, else the copy unpacked from Ubuntu's package into ~/estavo-stack/tools (no root needed)."""
	found = shutil.which("age")
	local = STACK / "tools" / "age" / "usr" / "bin" / "age"
	if found:
		return found
	if local.exists():
		return str(local)
	raise SystemExit("age is not installed: sudo apt install age, or unpack Ubuntu's age package into ~/estavo-stack/tools/age")


def recipients(platform_path=registry.PLATFORM) -> list:
	"""Flexsource's age public key(s) from ops/platform.yaml (public keys, not secrets)."""
	data = yaml.safe_load(pathlib.Path(platform_path).read_text()) if pathlib.Path(platform_path).exists() else {}
	keys = ((data or {}).get("backup") or {}).get("age_recipients") or []
	bad = [k for k in keys if not (isinstance(k, str) and AGE_RECIPIENT.match(k))]
	if bad:
		raise SystemExit(f"ops/platform.yaml backup.age_recipients: not an age public key: {bad}")
	if not keys:
		raise SystemExit("no backup recipient: put Flexsource's age public key in ops/platform.yaml under backup.age_recipients")
	return keys
COUNTED = ("tabCompany", "tabUser", "tabCustomer", "tabUnit", "tabSales Invoice", "tabPayment Entry", "tabGL Entry")


def env() -> dict:
	out = {}
	path = STACK / ".env"
	if path.exists():
		for line in path.read_text().splitlines():
			if "=" in line and not line.lstrip().startswith("#"):
				k, v = line.split("=", 1)
				out[k.strip()] = v.strip()
	return out


def stack(*args, **kw) -> subprocess.CompletedProcess:
	return subprocess.run([str(REPO / "ops" / "stack.sh"), *args], **kw)


CONSOLE = "console"  # the Master console site: not a registry tenant, but it holds the operators and their 2FA secrets (21 Dec, Q55)


def console_site() -> str | None:
	return (registry.load_platform().get("console") or {}).get("site_name")


def tenant(tid: str) -> dict:
	if tid == CONSOLE and console_site():
		return {"id": CONSOLE, "site_name": console_site(), "backup": {"r2_prefix": CONSOLE}}
	tenants = registry.load()
	if tid not in tenants:
		raise SystemExit(f"unknown tenant {tid!r}")
	return tenants[tid]


def key_path(tid: str) -> pathlib.Path:
	return KEYS / f"{tid}.key"


def log(entry: dict):
	BACKUPS.mkdir(parents=True, exist_ok=True)
	with open(LOG, "a") as f:
		f.write(json.dumps({"at": dt.datetime.now().isoformat(timespec="seconds"), **entry}) + "\n")


# --- run ------------------------------------------------------------------------------------------------------------------

DEFAULT_KEEP = 14
STAMP = re.compile(r"-(\d{8}-\d{6})(?:-([a-z0-9-]+))?\.tar\.(?:age|enc)$")  # the stamp, and an optional label such as pre-restore


def run_one(tid: str, upload: bool, keep: int, label: str = "") -> dict:
	if tid == HOOKS:
		return run_hooks(upload, keep)
	t = tenant(tid)
	site, prefix = t["site_name"], t["backup"]["r2_prefix"]
	encrypt = [age_bin(), "-e", *[x for r in recipients() for x in ("-r", r)]]
	stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
	inside = INSIDE.format(site=site, stamp=stamp)
	started = time.monotonic()
	r = stack("exec", "-T", "backend", "bench", "--site", site, "backup", "--with-files", "--compress", "--backup-path", inside,
		capture_output=True, text=True)
	if r.returncode:
		raise SystemExit(f"{tid}: bench backup failed: {(r.stderr or r.stdout)[-400:]}")
	out_dir = BACKUPS / tid
	out_dir.mkdir(parents=True, exist_ok=True)
	if label and not re.fullmatch(r"[a-z0-9-]{1,30}", label):
		raise SystemExit("a label is lowercase letters, digits and dashes")
	target = out_dir / f"{site}-{stamp}{'-' + label if label else ''}.tar.age"
	try:
		with open(target, "wb") as out:
			tar = subprocess.Popen([str(REPO / "ops" / "stack.sh"), "exec", "-T", "backend", "tar", "-C", inside, "-cf", "-", "."],
				stdout=subprocess.PIPE)
			enc = subprocess.run(encrypt, stdin=tar.stdout, stdout=out)
			tar.stdout.close()
			if tar.wait() or enc.returncode:
				raise SystemExit(f"{tid}: packing or encrypting the backup failed")
	except BaseException:
		target.unlink(missing_ok=True)
		raise
	finally:
		stack("exec", "-T", "backend", "rm", "-rf", inside, capture_output=True)  # the plain copy inside the container
	digest = hashlib.sha256(target.read_bytes()).hexdigest()
	(target.with_suffix(target.suffix + ".sha256")).write_text(f"{digest}  {target.name}\n")
	result = {"tenant": tid, "site": site, "file": str(target), "bytes": target.stat().st_size, "sha256": digest,
		"seconds": round(time.monotonic() - started, 1), "uploaded": False}
	if upload:
		result["uploaded"] = upload_one(target, prefix)
	result["pruned"] = prune(tid, keep)
	log({"action": "run", **result, **({"label": label} if label else {})})
	return result


HOOKS = "hooks"  # the estavo-hooks ledger (licence credit, invoices, receipts, platform settings): its own backup set, `hooks`
LEDGER_COPY = ("import sqlite3, sys; src = sqlite3.connect('/data/ledger.sqlite'); dst = sqlite3.connect(sys.argv[1]); "
	"src.backup(dst); ok = dst.execute('pragma integrity_check').fetchone()[0]; "
	"rows = dst.execute('select count(*) from wallet_entries').fetchone()[0]; dst.close(); "
	"print(ok, rows); sys.exit(0 if ok == 'ok' else 1)")


def run_hooks(upload: bool, keep: int) -> dict:
	"""The ledger is one SQLite file in the hooks-data volume. SQLite's online backup gives a consistent copy while hooks
	keeps running (no lock held for long, no half-written page); the copy is integrity-checked before it leaves the container,
	then packed, encrypted with age and uploaded like a site backup (prefix `hooks`)."""
	encrypt = [age_bin(), "-e", *[x for r in recipients() for x in ("-r", r)]]
	stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
	inside = f"/tmp/ledger-backup-{stamp}"
	started = time.monotonic()
	py = "/home/frappe/frappe-bench/env/bin/python"
	stack("exec", "-T", "hooks", "mkdir", "-p", inside, capture_output=True)
	r = stack("exec", "-T", "hooks", py, "-c", LEDGER_COPY, f"{inside}/ledger.sqlite", capture_output=True, text=True)
	if r.returncode:
		stack("exec", "-T", "hooks", "rm", "-rf", inside, capture_output=True)
		raise SystemExit(f"{HOOKS}: ledger copy failed or did not pass the integrity check: {(r.stderr or r.stdout)[-300:]}")
	out_dir = BACKUPS / HOOKS
	out_dir.mkdir(parents=True, exist_ok=True)
	target = out_dir / f"ledger-{stamp}.tar.age"
	try:
		with open(target, "wb") as out:
			tar = subprocess.Popen([str(REPO / "ops" / "stack.sh"), "exec", "-T", "hooks", "tar", "-C", inside, "-cf", "-", "."],
				stdout=subprocess.PIPE)
			enc = subprocess.run(encrypt, stdin=tar.stdout, stdout=out)
			tar.stdout.close()
			if tar.wait() or enc.returncode:
				raise SystemExit(f"{HOOKS}: packing or encrypting the ledger backup failed")
	except BaseException:
		target.unlink(missing_ok=True)
		raise
	finally:
		stack("exec", "-T", "hooks", "rm", "-rf", inside, capture_output=True)
	digest = hashlib.sha256(target.read_bytes()).hexdigest()
	(target.with_suffix(target.suffix + ".sha256")).write_text(f"{digest}  {target.name}\n")
	result = {"tenant": HOOKS, "site": "ledger", "file": str(target), "bytes": target.stat().st_size, "sha256": digest,
		"ledger_rows": r.stdout.split()[-1] if r.stdout.split() else "?", "seconds": round(time.monotonic() - started, 1), "uploaded": False}
	if upload:
		result["uploaded"] = upload_one(target, HOOKS)
	result["pruned"] = prune(HOOKS, keep)
	log({"action": "run", **result})
	return result


def backup_alert(failed: list, not_uploaded: list, why: dict | None = None):
	"""(subject, body) of the alert for a night's run, or None when every backup was made and uploaded. A backup that failed, and one
	that was made but not copied off the server (uploaded: False), are both a night without a safe copy."""
	if not failed and not not_uploaded:
		return None
	lines = []
	if failed:
		lines.append("Backups that FAILED: " + ", ".join(failed))
		lines += [f"  {t}: {str((why or {}).get(t, ''))[:200]}" for t in failed]
	if not_uploaded:
		lines.append("Backups made but NOT uploaded (no copy off the server): " + ", ".join(not_uploaded))
		lines.append("  Check ~/estavo-stack/secrets/rclone.conf and ESTAVO_R2_BUCKET in .env, and the cron log (backups/cron.log).")
	return ("ESTAVO nightly backup needs attention", "\n".join(lines))


def send_alert(subject: str, body: str):
	"""An e-mail from alerts@ to Flexsource (the same path as the licence alerts). Never raises: the cron log keeps the lines too."""
	try:
		import importlib

		importlib.import_module("license").alert_ops(subject, body)
	except Exception as e:  # noqa: BLE001
		print(f"(the backup alert e-mail could not be sent: {type(e).__name__})", file=sys.stderr)


def upload_one(path: pathlib.Path, prefix: str) -> bool:
	bucket = env().get("ESTAVO_R2_BUCKET")
	if not (RCLONE_CONF.exists() and bucket):
		return False
	for name in (path.name, path.name + ".sha256"):
		r = subprocess.run(["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
			"-v", f"{RCLONE_CONF}:/config/rclone/rclone.conf:ro", "-v", f"{path.parent}:/data:ro",
			"rclone/rclone:1.68", "copyto", f"/data/{name}", f"r2:{bucket}/{prefix}/{name}"], capture_output=True, text=True)
		if r.returncode:
			raise SystemExit(f"upload of {name} failed: {r.stderr[-300:]}")
	return True


def backups_of(tid: str) -> list:
	"""Newest first, by the stamp in the name (age and legacy openssl files together)."""
	if not (BACKUPS / tid).exists():
		return []
	files = [*(BACKUPS / tid).glob("*.tar.age"), *(BACKUPS / tid).glob("*.tar.enc")]
	return sorted(files, key=lambda p: (STAMP.search(p.name).group(1) if STAMP.search(p.name) else ""), reverse=True)


def labelled(path: pathlib.Path) -> bool:
	m = STAMP.search(path.name)
	return bool(m and m.group(2))


def prune(tid: str, keep: int) -> int:
	"""Local copies beyond the newest `keep` (the R2 copies follow the bucket's own lifecycle rule)."""
	n = 0
	for old in [p for p in backups_of(tid) if not labelled(p)][keep:]:  # a labelled copy (pre-restore) is never pruned: remove it by hand
		old.unlink()
		old.with_suffix(old.suffix + ".sha256").unlink(missing_ok=True)
		n += 1
	return n


def active_here() -> list:
	bench = env().get("ESTAVO_BENCH", "billing-main")
	found = [tid for tid, t in registry.load().items() if t.get("bench") == bench and t.get("status") == "active" and not t.get("training_of")]  # a practice site is reset nightly: nothing to back up
	return found + ([CONSOLE] if console_site() else []) + [HOOKS]


# --- verify (restore test) ----------------------------------------------------------------------------------------------

def live_counts(site: str) -> dict:
	sql = " union all ".join(f"select '{t}', count(*) from `{t}`" for t in COUNTED)
	r = stack("exec", "-T", "backend", "bench", "--site", site, "mariadb", "-N", "-e", sql, capture_output=True, text=True)
	return {line.split("\t")[0]: int(line.split("\t")[1]) for line in r.stdout.splitlines() if "\t" in line}


def check_file(tid: str, file: str | None) -> pathlib.Path:
	"""The backup exists, matches its SHA-256 and, for age, starts with an age header with at least one recipient."""
	path = pathlib.Path(file) if file else (backups_of(tid) or [None])[0]
	if path and not path.is_absolute() and not path.exists():
		path = BACKUPS / tid / path.name
	if not path or not path.exists():
		raise SystemExit(f"{tid}: no backup to verify")
	digest_file = path.with_suffix(path.suffix + ".sha256")
	if not digest_file.exists():
		raise SystemExit(f"{path.name}: no SHA-256 file")
	if digest_file.read_text().split()[0] != hashlib.sha256(path.read_bytes()).hexdigest():
		raise SystemExit(f"{path.name}: SHA-256 does not match")
	if path.suffix == ".age":
		with open(path, "rb") as f:
			head = f.read(4096)
		if not head.startswith(AGE_HEADER) or b"\n-> X25519 " not in head:
			raise SystemExit(f"{path.name}: not an age file for an X25519 recipient")
	return path


def verify(tid: str, file: str | None, decrypted=None):
	"""Without `decrypted`: the integrity check the server can make. With the decrypted tar (a binary stream, decrypted
	off the server): the full restore test."""
	t = tenant(tid)
	site = t["site_name"]
	path = check_file(tid, file)
	if decrypted is None and path.suffix == ".age":
		print(f"{path.name}: SHA-256 and age header OK. The server cannot decrypt it (the private key is off-server); "
		      "for the full restore test pipe the decrypted tar in with --decrypted - (see ops/backup.py --help).")
		log({"action": "verify", "tenant": tid, "file": str(path), "ok": True, "integrity_only": True})
		return
	with tempfile.TemporaryDirectory(prefix="estavo-restore-") as tmp:
		if decrypted is not None:
			try:
				decrypted.fileno()
				untar = subprocess.run(["tar", "-C", tmp, "-xf", "-"], stdin=decrypted, capture_output=True)
			except (AttributeError, OSError, ValueError):  # an in-memory stream (tests)
				untar = subprocess.run(["tar", "-C", tmp, "-xf", "-"], input=decrypted.read(), capture_output=True)
			if untar.returncode:
				raise SystemExit(f"{path.name}: the decrypted stream is not a complete tar")
		else:  # a legacy openssl backup, while its per-tenant key still exists
			if not key_path(tid).exists():
				raise SystemExit(f"{path.name}: legacy backup and no key for it at {key_path(tid)}")
			with open(path, "rb") as src:
				dec = subprocess.Popen(OPENSSL + ["-d", "-pass", f"file:{key_path(tid)}"], stdin=src, stdout=subprocess.PIPE)
				untar = subprocess.run(["tar", "-C", tmp, "-xf", "-"], stdin=dec.stdout)
				dec.stdout.close()
				if dec.wait() or untar.returncode:
					raise SystemExit(f"{path.name}: cannot be decrypted with {tid}'s key")
		files = [p.name for p in pathlib.Path(tmp).iterdir()]
		db = next((f for f in files if f.endswith("-database.sql.gz")), None)
		conf = next((f for f in files if f.endswith("site_config_backup.json")), None)
		print(f"{path.name}: decrypted; database {'yes' if db else 'MISSING'}, site config {'yes' if conf else 'MISSING'}, "
			f"public files {'yes' if any(f.endswith('-files.tgz') for f in files) else 'no'}, "
			f"private files {'yes' if any(f.endswith('-private-files.tgz') for f in files) else 'no'}")
		if not (db and conf):
			raise SystemExit("restore test FAILED: the archive is incomplete")
		restored = restore_counts(pathlib.Path(tmp) / db)
	live = live_counts(site)
	worse = []
	for table in COUNTED:
		a, b = restored.get(table), live.get(table)
		print(f"  {table:<22} backup {a!s:>8}   live {b!s:>8}")
		if a is None or (b is not None and a > b):
			worse.append(table)
	ok = not worse
	log({"action": "verify", "tenant": tid, "file": str(path), "ok": ok, "restored": restored, "live": live})
	print("restore test passed" if ok else f"restore test FAILED: {', '.join(worse)}")
	if not ok:
		raise SystemExit(1)


def restore_counts(dump: pathlib.Path) -> dict:
	"""Load the dump into a throwaway MariaDB container (no network, removed afterwards) and count the key tables."""
	name = f"estavo-restore-test-{os.getpid()}"
	password = secrets.token_urlsafe(16)  # the throwaway server's own, never stored
	subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "none", "-e", f"MARIADB_ROOT_PASSWORD={password}",
		"-v", f"{dump.parent}:/dump:ro", "mariadb:11.8"], check=True, capture_output=True)
	try:
		mysql = ["docker", "exec", "-i", "-e", f"MYSQL_PWD={password}", name, "mariadb", "-uroot"]
		ready = 0
		for _ in range(300):  # up to 10 minutes on a busy disk; the image starts a temporary server first: two good logins in a row
			ok = subprocess.run(mysql + ["-e", "select 1"], capture_output=True).returncode == 0
			ready = ready + 1 if ok else 0
			if ready >= 2:
				break
			time.sleep(2)
		else:
			raise SystemExit("restore test FAILED: the throwaway MariaDB did not start")
		if subprocess.run(mysql + ["-e", "create database r"], capture_output=True).returncode:
			raise SystemExit("restore test FAILED: could not create the scratch database")
		r = subprocess.run(["docker", "exec", "-e", f"MYSQL_PWD={password}", name, "bash", "-c",
			f"zcat /dump/{dump.name} | mariadb -uroot r"], capture_output=True, text=True)
		if r.returncode:
			raise SystemExit(f"restore test FAILED: the database did not load: {r.stderr[-300:]}")
		sql = " union all ".join(f"select '{t}', count(*) from `{t}`" for t in COUNTED)
		out = subprocess.run(mysql + ["-N", "r", "-e", sql], capture_output=True, text=True).stdout
		return {line.split("\t")[0]: int(line.split("\t")[1]) for line in out.splitlines() if "\t" in line}
	finally:
		subprocess.run(["docker", "stop", name], capture_output=True)  # --rm: the throwaway container goes with it


def main():
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	sub = ap.add_subparsers(dest="cmd", required=True)
	p = sub.add_parser("run")
	p.add_argument("tenants", nargs="*")
	p.add_argument("--all", action="store_true")
	p.add_argument("--no-upload", action="store_true")
	p.add_argument("--keep", type=int, default=DEFAULT_KEEP)
	p.add_argument("--label", default="", help="a name added to the file (for example pre-restore); a labelled copy is never pruned")
	sub.add_parser("list").add_argument("tenant")
	p = sub.add_parser("restore")
	p.add_argument("tenant")
	p.add_argument("tar", help="the DECRYPTED backup tar (decrypted off the server)")
	p.add_argument("--confirm-site", required=True, help="the tenant's site name, typed in full")
	p.add_argument("--no-snapshot", action="store_true", help="skip the pre-restore copy of what is there now (not recommended)")
	p = sub.add_parser("restore-scratch")
	p.add_argument("tenant")
	p.add_argument("tar")
	p = sub.add_parser("scratch-get")
	p.add_argument("tenant")
	p.add_argument("doctype")
	p.add_argument("--name")
	p.add_argument("--limit", type=int, default=20)
	sub.add_parser("drop-scratch").add_argument("tenant")
	p = sub.add_parser("restore-hooks")
	p.add_argument("tar", help="the DECRYPTED ledger backup tar")
	p.add_argument("--replace", action="store_true", help="put it in place of the live ledger (without it nothing is changed)")
	p.add_argument("--confirm-host")
	p.add_argument("--floor", action="append", default=[], metavar="KIND-YEAR:NUMBER", help="FLX-2027:123: numbers up to this were already issued")
	p.add_argument("--reason", default="")
	p.add_argument("--volume", default="estavo_hooks-data", help=argparse.SUPPRESS)
	p = sub.add_parser("verify")
	p.add_argument("tenant")
	p.add_argument("file", nargs="?")
	p.add_argument("--decrypted", choices=["-"], help="read the decrypted tar from stdin (decrypted off the server)")
	a = ap.parse_args()
	if a.cmd == "run":
		tids = active_here() if a.all else a.tenants
		if not tids:
			raise SystemExit("name tenants or pass --all")
		failed, not_uploaded, why = [], [], {}
		for tid in tids:
			try:
				r = run_one(tid, upload=not a.no_upload, keep=max(1, a.keep), label=a.label if tid != HOOKS else "")
				print(f"{tid}: {r['bytes']:,} bytes in {r['seconds']} s, uploaded: {r['uploaded']}, pruned {r['pruned']}")
				if not a.no_upload and not r["uploaded"]:
					not_uploaded.append(tid)
			except SystemExit as e:
				failed.append(tid)
				why[tid] = str(e)
				print(e, file=sys.stderr)
				log({"action": "run", "tenant": tid, "failed": str(e)})
		told = backup_alert(failed, not_uploaded, why)
		if told:
			send_alert(*told)
		if failed:
			raise SystemExit(f"FAILED: {', '.join(failed)}")
	elif a.cmd == "list":
		for path in backups_of(a.tenant):
			print(f"{path.name}\t{path.stat().st_size:,}")
	elif a.cmd == "verify":
		verify(a.tenant, a.file, sys.stdin.buffer if a.decrypted else None)
	else:
		import restore

		if a.cmd == "restore":
			restore.restore(a.tenant, a.tar, a.confirm_site, snapshot=not a.no_snapshot)
		elif a.cmd == "restore-scratch":
			restore.restore_scratch(a.tenant, a.tar)
		elif a.cmd == "scratch-get":
			restore.scratch_get(a.tenant, a.doctype, a.name, a.limit)
		elif a.cmd == "drop-scratch":
			restore.drop_scratch(a.tenant)
		elif a.cmd == "restore-hooks":
			restore.restore_hooks(a.tar, a.replace, a.confirm_host or "", a.floor, a.volume, a.reason)


if __name__ == "__main__":
	main()
