#!/usr/bin/env python3
"""Per-site backups of the ESTAVO tenants (spec section 11). Run on the ops host.

    ops/backup.py keygen <tenant>          create the tenant's backup encryption key (never printed)
    ops/backup.py run <tenant>... | --all  back up each active tenant site of this bench [--no-upload] [--keep N]
    ops/backup.py list <tenant>            the local backups, newest first
    ops/backup.py verify <tenant> [file]   restore test: decrypt, check the archive, load the database into a
                                           throwaway MariaDB container and compare row counts with the live site

A backup is `bench --site <site> backup --with-files --compress` (database, public and private files, and the site's
site_config.json), streamed out of the container as one tar, encrypted with AES-256 (openssl, PBKDF2) under the
tenant's own key, and kept in ~/estavo-stack/backups/<tenant>/ with its SHA-256. When ~/estavo-stack/secrets/rclone.conf
exists and .env names ESTAVO_R2_BUCKET, it is also copied to r2:<bucket>/<r2_prefix>/ (the prefix from the registry).
Each tenant's key is ~/estavo-stack/secrets/backup/<tenant>.key (mode 600): record it off-server, because without it
the backup cannot be read. Restoring one tenant never touches another.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import pathlib
import secrets
import subprocess
import sys
import tempfile
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
STACK = pathlib.Path(os.environ.get("ESTAVO_STACK", pathlib.Path.home() / "estavo-stack"))
sys.path.insert(0, str(REPO / "ops"))
import registry  # noqa: E402

KEYS = STACK / "secrets" / "backup"
BACKUPS = STACK / "backups"
RCLONE_CONF = STACK / "secrets" / "rclone.conf"
LOG = BACKUPS / "backup-log.jsonl"
INSIDE = "/home/frappe/frappe-bench/sites/{site}/private/backups/estavo-{stamp}"
OPENSSL = ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-salt"]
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


def tenant(tid: str) -> dict:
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


# --- keygen -------------------------------------------------------------------------------------------------------------

def keygen(tid: str):
	tenant(tid)
	KEYS.mkdir(parents=True, exist_ok=True)
	os.chmod(KEYS, 0o700)
	path = key_path(tid)
	if path.exists():
		raise SystemExit(f"{path} exists: a tenant's backup key is never replaced (older backups need it)")
	fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
	with os.fdopen(fd, "w") as f:
		f.write(secrets.token_urlsafe(48))
	print(f"created {path} (mode 600). Record it off-server: without it this tenant's backups cannot be read.")


# --- run ------------------------------------------------------------------------------------------------------------------

def run_one(tid: str, upload: bool, keep: int) -> dict:
	t = tenant(tid)
	site, prefix = t["site_name"], t["backup"]["r2_prefix"]
	key = key_path(tid)
	if not key.exists():
		raise SystemExit(f"{tid}: no backup key; run: ops/backup.py keygen {tid}")
	stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
	inside = INSIDE.format(site=site, stamp=stamp)
	started = time.monotonic()
	r = stack("exec", "-T", "backend", "bench", "--site", site, "backup", "--with-files", "--compress", "--backup-path", inside,
		capture_output=True, text=True)
	if r.returncode:
		raise SystemExit(f"{tid}: bench backup failed: {(r.stderr or r.stdout)[-400:]}")
	out_dir = BACKUPS / tid
	out_dir.mkdir(parents=True, exist_ok=True)
	target = out_dir / f"{site}-{stamp}.tar.enc"
	try:
		with open(target, "wb") as out:
			tar = subprocess.Popen([str(REPO / "ops" / "stack.sh"), "exec", "-T", "backend", "tar", "-C", inside, "-cf", "-", "."],
				stdout=subprocess.PIPE)
			enc = subprocess.run(OPENSSL + ["-pass", f"file:{key}"], stdin=tar.stdout, stdout=out)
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
	log({"action": "run", **result})
	return result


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
	return sorted((BACKUPS / tid).glob("*.tar.enc"), reverse=True) if (BACKUPS / tid).exists() else []


def prune(tid: str, keep: int) -> int:
	"""Local copies beyond the newest `keep` (the R2 copies follow the bucket's own lifecycle rule)."""
	n = 0
	for old in backups_of(tid)[keep:]:
		old.unlink()
		old.with_suffix(old.suffix + ".sha256").unlink(missing_ok=True)
		n += 1
	return n


def active_here() -> list:
	bench = env().get("ESTAVO_BENCH", "billing-main")
	return [tid for tid, t in registry.load().items() if t.get("bench") == bench and t.get("status") == "active"]


# --- verify (restore test) ----------------------------------------------------------------------------------------------

def live_counts(site: str) -> dict:
	sql = " union all ".join(f"select '{t}', count(*) from `{t}`" for t in COUNTED)
	r = stack("exec", "-T", "backend", "bench", "--site", site, "mariadb", "-N", "-e", sql, capture_output=True, text=True)
	return {line.split("\t")[0]: int(line.split("\t")[1]) for line in r.stdout.splitlines() if "\t" in line}


def verify(tid: str, file: str | None):
	t = tenant(tid)
	site = t["site_name"]
	path = pathlib.Path(file) if file else (backups_of(tid) or [None])[0]
	if not path or not path.exists():
		raise SystemExit(f"{tid}: no backup to verify")
	digest_file = path.with_suffix(path.suffix + ".sha256")
	if digest_file.exists() and digest_file.read_text().split()[0] != hashlib.sha256(path.read_bytes()).hexdigest():
		raise SystemExit(f"{path.name}: SHA-256 does not match")
	with tempfile.TemporaryDirectory(prefix="estavo-restore-") as tmp:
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
	sub.add_parser("keygen").add_argument("tenant")
	p = sub.add_parser("run")
	p.add_argument("tenants", nargs="*")
	p.add_argument("--all", action="store_true")
	p.add_argument("--no-upload", action="store_true")
	p.add_argument("--keep", type=int, default=14)
	sub.add_parser("list").add_argument("tenant")
	p = sub.add_parser("verify")
	p.add_argument("tenant")
	p.add_argument("file", nargs="?")
	a = ap.parse_args()
	if a.cmd == "keygen":
		keygen(a.tenant)
	elif a.cmd == "run":
		tids = active_here() if a.all else a.tenants
		if not tids:
			raise SystemExit("name tenants or pass --all")
		failed = []
		for tid in tids:
			try:
				r = run_one(tid, upload=not a.no_upload, keep=max(1, a.keep))
				print(f"{tid}: {r['bytes']:,} bytes in {r['seconds']} s, uploaded: {r['uploaded']}, pruned {r['pruned']}")
			except SystemExit as e:
				failed.append(tid)
				print(e, file=sys.stderr)
				log({"action": "run", "tenant": tid, "failed": str(e)})
		if failed:
			raise SystemExit(f"FAILED: {', '.join(failed)}")
	elif a.cmd == "list":
		for path in backups_of(a.tenant):
			print(f"{path.name}\t{path.stat().st_size:,}")
	elif a.cmd == "verify":
		verify(a.tenant, a.file)


if __name__ == "__main__":
	main()
