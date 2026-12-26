#!/usr/bin/env python3
"""The restore commands of docs/runbook-data-recovery.md (sections 5 and 6), used through ops/backup.py and ops/tenant.py:

    ops/tenant.py maintenance <tenant> on|off                         freeze a site while it is restored
    ops/backup.py restore <tenant> <restore.tar> --confirm-site SITE  Scenario A: replace a frozen tenant's data from a decrypted backup
    ops/backup.py restore-scratch <tenant> <restore.tar>              Scenario B: the backup in a throwaway site, away from everything
    ops/backup.py scratch-get <tenant> <doctype> [--name N]           read a record of the scratch site (read-only)
    ops/backup.py drop-scratch <tenant>                               remove the scratch site (only a scratch site, by its exact name)
    ops/backup.py restore-hooks <ledger.tar> [--replace ...]          Scenario C: check, and with --replace restore, the payments ledger

The input is the DECRYPTED tar, made off the server with the private age key (the runbook, sections 3 and 4): the key is never on
billing-main, so these commands cannot decrypt anything themselves. Nothing here prints a secret."""
import datetime as dt
import json
import os
import pathlib
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "ops"))

SCRATCH_DOMAIN = "estavo.invalid"  # never resolvable: a scratch site cannot be reached by any name
SCRATCH_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*-scratch\." + re.escape(SCRATCH_DOMAIN) + r"$")
BENCH_DIR = "/home/frappe/frappe-bench"
ROOT_PW = '--db-root-username root --db-root-password "$(cat /run/secrets/db_root_password)"'  # read inside the container, never shown
PY = f"{BENCH_DIR}/env/bin/python"


def die(msg, code=1):
	print(msg, file=sys.stderr)
	raise SystemExit(code)


def B():
	import backup

	return backup


def stack(*args, **kw):
	return B().stack(*args, **kw)


def docker_run(args: list):
	"""One `docker run --rm ...` (the only direct docker call here: it works on a volume while the live service is stopped)."""
	return subprocess.run(["docker", "run", "--rm", *args], capture_output=True, text=True)


def site_of(tid: str) -> str:
	return B().tenant(tid)["site_name"]


def scratch_site(tid: str) -> str:
	return f"{tid}-scratch.{SCRATCH_DOMAIN}"


# -- maintenance mode ---------------------------------------------------------------------------------------------------------------
READ_FLAG = ("import json, sys; c = json.load(open(f'sites/{sys.argv[1]}/site_config.json')); print(int(bool(c.get(sys.argv[2], 0))))")


def site_flag(site: str, key: str) -> bool:
	r = stack("exec", "-T", "backend", PY, "-c", READ_FLAG, site, key, capture_output=True, text=True)
	return r.returncode == 0 and r.stdout.strip().endswith("1")


def maintenance(tid: str, state: str):
	"""Freeze (on) or unfreeze (off) one tenant's site. The registry's own `status: suspended` also uses maintenance mode; a provisioning
	run on a tenant that is `active` turns it off again, so do not provision a tenant while it is frozen for a restore."""
	if state not in ("on", "off"):
		die("maintenance is on or off")
	site = site_of(tid)
	r = stack("exec", "-T", "backend", "bench", "--site", site, "set-maintenance-mode", state, capture_output=True, text=True)
	if r.returncode:
		die(f"could not set maintenance mode {state} on {site}: {(r.stderr or r.stdout)[-300:]}")
	now = site_flag(site, "maintenance_mode")
	if now != (state == "on"):
		die(f"maintenance mode did not change on {site}")
	B().log({"action": "maintenance", "tenant": tid, "site": site, "state": state})
	print(json.dumps({"tenant": tid, "site": site, "maintenance_mode": state}))


# -- the decrypted archive ----------------------------------------------------------------------------------------------------------
def inspect_tar(path: pathlib.Path) -> dict:
	"""The parts of a bench backup in the tar: the database dump, the site config copy and the file archives. Refuses anything that
	could write outside the target (an absolute path, `..`, a link) or that lacks the database or the config copy."""
	if not path.exists():
		die(f"{path}: no such file")
	r = subprocess.run(["tar", "-tvf", str(path)], capture_output=True, text=True)
	if r.returncode:
		die(f"{path.name}: not a readable tar (a decrypted backup is needed; this one may still be encrypted)")
	names = []
	for line in r.stdout.splitlines():
		kind = line[:1]
		name = line.split(None, 5)[-1].split(" -> ")[0].removeprefix("./")
		if kind not in ("-", "d") or name.startswith("/") or ".." in pathlib.PurePosixPath(name).parts:
			die(f"{path.name}: refuses an unsafe entry: {name!r}")
		if kind == "-":
			names.append(name)
	if any("/" in n for n in names):
		die(f"{path.name}: unexpected folders inside the backup")
	parts = {"db": next((n for n in names if n.endswith("-database.sql.gz")), None),
	         "conf": next((n for n in names if n.endswith("site_config_backup.json")), None),
	         "files": next((n for n in names if n.endswith("-files.tgz") and not n.endswith("-private-files.tgz")), None),
	         "private": next((n for n in names if n.endswith("-private-files.tgz")), None)}
	if not (parts["db"] and parts["conf"]):
		die(f"{path.name}: incomplete: needs the database dump and site_config_backup.json (found: {', '.join(names) or 'nothing'})")
	return parts


def unpack(path: pathlib.Path, site: str) -> str:
	"""Copy the archive's parts into the backend container (a folder under the site's private/backups) and return that folder."""
	dest = f"sites/{site}/private/backups/estavo-restore-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"
	stack("exec", "-T", "backend", "mkdir", "-p", dest, capture_output=True)
	with open(path, "rb") as f:
		r = stack("exec", "-T", "backend", "tar", "-C", dest, "-xf", "-", stdin=f, capture_output=True)
	if r.returncode:
		die(f"could not unpack the archive in the container: {(r.stderr or b'').decode(errors='replace')[-300:]}")
	return dest


KEY_SCRIPT = ("import json, sys\n"
              "site, conf = sys.argv[1], sys.argv[2]\n"
              "key = json.load(open(conf)).get('encryption_key')\n"
              "if not key:\n"
              "    print('the backup has no encryption key'); sys.exit(2)\n"
              "path = f'sites/{site}/site_config.json'\n"
              "cfg = json.load(open(path)); cfg['encryption_key'] = key\n"
              "json.dump(cfg, open(path, 'w'), indent=1)\n"
              "print('encryption key restored')\n")


def bench_restore(site: str, folder: str, parts: dict):
	"""`bench restore` of the dump (and the file archives that are there), run inside the container with the database root password
	read there, never passed through this process."""
	cmd = f"bench --site {site} restore {folder}/{parts['db']} --force --non-interactive {ROOT_PW}"
	if parts["files"]:
		cmd += f" --with-public-files {folder}/{parts['files']}"
	if parts["private"]:
		cmd += f" --with-private-files {folder}/{parts['private']}"
	r = stack("exec", "-T", "backend", "bash", "-c", cmd, capture_output=True, text=True)
	if r.returncode:
		die(f"bench restore failed: {(r.stderr or r.stdout)[-500:]}")


def migrate(site: str):
	r = stack("exec", "-T", "backend", "bench", "--site", site, "migrate", capture_output=True, text=True)
	if r.returncode:
		die(f"migrate failed after the restore: {(r.stderr or r.stdout)[-400:]}")


# -- Scenario A ---------------------------------------------------------------------------------------------------------------------
def restore(tid: str, tar: str, confirm_site: str, snapshot: bool = True):
	"""Replace a tenant's data from a decrypted backup. Refuses unless the site is frozen and its name is typed as given, takes a snapshot of what
	is there first (it may hold entries made after the backup), restores, puts back the backup's encryption key (without it every stored
	password and API secret is unreadable) and migrates. The site stays frozen: unfreeze it after checking (`ops/tenant.py maintenance`)."""
	b = B()
	t = b.tenant(tid)
	site = t["site_name"]
	if confirm_site != site:
		die(f"REFUSED: --confirm-site must be exactly {site}")
	if not site_flag(site, "maintenance_mode"):
		die(f"REFUSED: {site} is not frozen. Run: ops/tenant.py maintenance {tid} on")
	path = pathlib.Path(tar).expanduser()
	parts = inspect_tar(path)
	if snapshot:
		print("snapshot of what is there now (pre-restore) ...")
		b.run_one(tid, upload=True, keep=b.DEFAULT_KEEP, label="pre-restore")
	folder = unpack(path, site)
	try:
		bench_restore(site, folder, parts)
		r = stack("exec", "-T", "backend", PY, "-", site, f"{folder}/{parts['conf']}", input=KEY_SCRIPT, capture_output=True, text=True)
		if r.returncode:
			die(f"the encryption key could not be put back: {r.stdout.strip() or r.stderr[-200:]}")
		migrate(site)
	finally:
		stack("exec", "-T", "backend", "rm", "-rf", folder, capture_output=True)  # the plain copy inside the container
	b.log({"action": "restore", "tenant": tid, "site": site, "from": path.name, "snapshot": snapshot})
	print(json.dumps({"tenant": tid, "site": site, "restored_from": path.name, "frozen": True,
	                  "next": [f"check the site through the admin channel", f"ops/tenant.py paystack-reconcile {tid} --since <restore point>",
	                           f"ops/tenant.py maintenance {tid} off"]}))


# -- Scenario B ---------------------------------------------------------------------------------------------------------------------
def restore_scratch(tid: str, tar: str):
	"""The backup in a throwaway site next to the live one. It cannot send anything (e-mails muted, its scheduler paused, none of the live
	site's tokens and no encryption key, so its stored passwords are unreadable) and no name resolves to it: read it with `scratch-get`."""
	b = B()
	site_of(tid)  # a real tenant (or the console)
	scratch = scratch_site(tid)
	exists = stack("exec", "-T", "backend", "test", "-d", f"sites/{scratch}", capture_output=True).returncode == 0
	if exists:
		die(f"{scratch} already exists: ops/backup.py drop-scratch {tid} first")
	path = pathlib.Path(tar).expanduser()
	parts = inspect_tar(path)
	print(f"creating {scratch} ...")
	r = stack("exec", "-T", "backend", "bash", "-c",
	          f'bench new-site {scratch} --mariadb-user-host-login-scope=% {ROOT_PW} --admin-password "$(head -c 24 /dev/urandom | base64)"',
	          capture_output=True, text=True)
	if r.returncode:
		die(f"could not create {scratch}: {(r.stderr or r.stdout)[-400:]}")
	try:
		for key, value in (("pause_scheduler", "1"), ("mute_emails", "1"), ("estavo_scratch", "1")):
			stack("exec", "-T", "backend", "bench", "--site", scratch, "set-config", key, value, "-p", capture_output=True)
		folder = unpack(path, scratch)
		try:
			bench_restore(scratch, folder, parts)  # the backup's encryption key is deliberately NOT put back
		finally:
			stack("exec", "-T", "backend", "rm", "-rf", folder, capture_output=True)
		migrate(scratch)
	except BaseException:
		print(f"restoring into {scratch} failed: it is left in place for inspection; remove it with ops/backup.py drop-scratch {tid}", file=sys.stderr)
		raise
	b.log({"action": "restore-scratch", "tenant": tid, "site": scratch, "from": path.name})
	print(json.dumps({"scratch_site": scratch, "from": path.name, "next": [f"ops/backup.py scratch-get {tid} <doctype> [--name N]",
	                                                                          f"ops/backup.py drop-scratch {tid}"]}))


def scratch_get(tid: str, doctype: str, name: str | None = None, limit: int = 20):
	scratch = scratch_site(tid)
	site_of(tid)
	if name:
		method, kwargs = "frappe.get_doc", {"doctype": doctype, "name": name}
	else:
		method, kwargs = "frappe.get_all", {"doctype": doctype, "fields": ["*"], "limit_page_length": int(limit), "order_by": "modified desc"}
	args = ["exec", "-T", "backend", "bench", "--site", scratch, "execute", method, "--kwargs", json.dumps(kwargs)]
	r = stack(*args, capture_output=True, text=True)
	if r.returncode:
		die(f"could not read {scratch}: {(r.stderr or r.stdout)[-300:]}")
	print(r.stdout.strip())


def drop_scratch(tid: str):
	"""Remove a scratch site and its database. Only a name of the exact scratch form is ever dropped: never a tenant's own site."""
	scratch = scratch_site(tid)
	site_of(tid)
	if not SCRATCH_NAME.match(scratch) or scratch == site_of(tid):
		die(f"REFUSED: {scratch} is not a scratch site")
	if stack("exec", "-T", "backend", "test", "-d", f"sites/{scratch}", capture_output=True).returncode != 0:
		die(f"{scratch} does not exist: nothing to drop")
	r = stack("exec", "-T", "backend", "bash", "-c", f"bench drop-site {scratch} --no-backup --force {ROOT_PW}", capture_output=True, text=True)
	if r.returncode:
		die(f"could not drop {scratch}: {(r.stderr or r.stdout)[-400:]}")
	B().log({"action": "drop-scratch", "tenant": tid, "site": scratch})
	print(json.dumps({"dropped": scratch}))


# -- Scenario C: the payments ledger -------------------------------------------------------------------------------------------------
LEDGER_TABLES = ("wallet_entries", "statements", "invoice_numbers", "receipts", "events", "shares", "subaccounts")


def read_ledger(path: pathlib.Path) -> dict:
	"""Integrity check and the figures that matter, from a ledger file (never modified: opened read-only)."""
	con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
	try:
		ok = con.execute("pragma integrity_check").fetchone()[0]
		counts = {t: con.execute(f"select count(*) from {t}").fetchone()[0] for t in LEDGER_TABLES
		          if con.execute("select 1 from sqlite_master where name = ?", (t,)).fetchone()}
		highest = {}
		for kind, table in (("FLX", "invoice_numbers"), ("RCT", "receipts")):
			if con.execute("select 1 from sqlite_master where name = ?", (table,)).fetchone():
				for year, top in con.execute(f"select year, max(serial) from {table} group by year"):
					highest[f"{kind}-{year}"] = top
		last = con.execute("select max(at) from wallet_entries").fetchone()[0] if "wallet_entries" in counts else None
	finally:
		con.close()
	return {"integrity": ok, "rows": counts, "highest_numbers": highest, "last_entry_at": last}


def extract_ledger(tar: pathlib.Path, into: pathlib.Path) -> pathlib.Path:
	r = subprocess.run(["tar", "-tf", str(tar)], capture_output=True, text=True)
	names = [n.removeprefix("./") for n in r.stdout.splitlines()]
	if r.returncode or "ledger.sqlite" not in names or any(n.startswith("/") or ".." in n for n in names):
		die(f"{tar.name}: not a decrypted ledger backup (it must hold ledger.sqlite)")
	if subprocess.run(["tar", "-C", str(into), "-xf", str(tar), "ledger.sqlite"], capture_output=True).returncode:
		subprocess.run(["tar", "-C", str(into), "-xf", str(tar), "./ledger.sqlite"], check=True, capture_output=True)
	return into / "ledger.sqlite"


def restore_hooks(tar: str, replace: bool = False, confirm_host: str = "", floors: list | None = None, volume: str = "estavo_hooks-data",
                  reason: str = ""):
	"""Check a decrypted ledger backup and, only with --replace, put it in place of the live ledger. Without --replace nothing is touched:
	the file's integrity and its highest FLX and RCT numbers are printed. With --replace: the live hooks services are stopped, the current
	ledger is kept beside the new one (`ledger.sqlite.pre-restore-<stamp>`), the file is put in place, each `--floor KIND-YEAR:NUMBER`
	is recorded so a number already sent to a client is never issued again, and hooks is started again."""
	path = pathlib.Path(tar).expanduser()
	with tempfile.TemporaryDirectory(prefix="estavo-ledger-") as tmp:
		ledger = extract_ledger(path, pathlib.Path(tmp))
		info = read_ledger(ledger)
		print(json.dumps({"file": path.name, **info}, indent=1))
		if info["integrity"] != "ok":
			die("REFUSED: the ledger file did not pass its integrity check")
		if not replace:
			print("nothing changed. To put it in place: --replace --confirm-host billing-main [--floor FLX-2027:123 ...] --reason \"...\"")
			return
		bench = B().env().get("ESTAVO_BENCH", "billing-main")
		if confirm_host != bench:
			die(f"REFUSED: --confirm-host must be {bench}")
		if len((reason or "").strip()) < 3:
			die("REFUSED: --reason is required")
		parsed = []
		for f in floors or []:
			m = re.fullmatch(r"(FLX|RCT)-(\d{4}):(\d{1,9})", f)
			if not m:
				die(f"--floor is KIND-YEAR:NUMBER, for example FLX-2027:123, not {f!r}")
			parsed.append((m.group(1), int(m.group(2)), int(m.group(3))))
		live = volume == "estavo_hooks-data"
		stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
		if live:
			stack("stop", "hooks-public", "hooks", capture_output=True)
		try:
			script = ("set -e; cd /data; if [ -f ledger.sqlite ]; then mv ledger.sqlite ledger.sqlite.pre-restore-" + stamp + "; fi; "
			          "rm -f ledger.sqlite-wal ledger.sqlite-shm; cp /restore/ledger.sqlite ledger.sqlite; chmod 600 ledger.sqlite")
			r = docker_run(["-v", f"{volume}:/data", "-v", f"{tmp}:/restore:ro", "--user", "0:0", "--entrypoint", "sh",
			                os.environ.get("ESTAVO_IMAGE_REF", "estavo-platform:main"), "-c", script])
			if r.returncode:
				die(f"could not put the ledger in place: {(r.stderr or r.stdout)[-300:]}")
			if parsed:
				calls = "; ".join(f"l.set_number_floor({k!r}, {y}, {n}, 'restore-hooks', {('after a restore: ' + reason.strip())!r})" for k, y, n in parsed)
				code = ("import sys, pathlib; sys.path.insert(0, '/home/frappe/frappe-bench/apps/estate_ops/services/hooks'); "
				        "sys.path.insert(0, '/home/frappe/frappe-bench/apps/estate_ops'); from estavo_hooks.ledger import Ledger; "
				        "l = Ledger(pathlib.Path('/data/ledger.sqlite')); " + calls)  # the ledger creates number_floors itself if the old file lacks it
				r = docker_run(["-v", f"{volume}:/data", "--user", "0:0", "--entrypoint", PY,
				                os.environ.get("ESTAVO_IMAGE_REF", "estavo-platform:main"), "-c", code])
				if r.returncode:
					die(f"the number floors could not be recorded: {(r.stderr or r.stdout)[-300:]}")
		finally:
			if live:
				stack("up", "-d", "hooks", "hooks-public", capture_output=True)
		B().log({"action": "restore-hooks", "file": path.name, "volume": volume, "floors": [f"{k}-{y}:{n}" for k, y, n in parsed], "reason": reason})
		print(json.dumps({"restored": path.name, "volume": volume, "floors": [f"{k}-{y}:{n}" for k, y, n in parsed],
		                  "previous_ledger_kept_as": f"ledger.sqlite.pre-restore-{stamp}",
		                  "next": ["ops/tenant.py wallet <tenant> agrees with the latest statement",
		                           "ops/tenant.py paystack-reconcile <tenant> --since <restore point> for each tenant"]}))
