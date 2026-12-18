#!/usr/bin/env python3
"""Issue, renew, show and apply ESTAVO licences (spec section 9). Run on the ops host by ESTAVO Master only.

    ops/license.py keygen [--kid estavo-2026-1]
    ops/license.py issue <tenant> --mode demo --months 1|2|3 [--grace-weeks N]
    ops/license.py issue <tenant> --mode term --years 1..5 [--grace-weeks N]
    ops/license.py issue <tenant> --mode perpetual [--grace-weeks N]
    ops/license.py issue <tenant> --mode perpetual --method resident --fee-percent P | --fee-fixed-naira N [--unpaid-days 14]
    ops/license.py renew <tenant> --years 1..5 [--grace-weeks N]
    ops/license.py show <tenant>

A customer tenant (not `staging: true` in the registry) needs --confirm --requested-by "<name>" on issue and renew;
the requester is logged with the licence. Staging tenants are licensed without them.
    ops/license.py apply <tenant> <licence.json>        (install a licence file issued earlier)
    ops/license.py ensure <tenant>     (provisioning: a staging tenant without a valid licence gets a 3-month demo;
                                        any other tenant without one is refused)
    ops/license.py entitlements <tenant> --grants a,b,c   (sign and install entitlements; run by ops/features.py)
    ops/license.py digest              (the platform digest: one line per tenant on this bench needing attention)

The private signing key lives in ~/.config/estavo/licence/<kid>.key (mode 600): outside ~/estavo-stack and every
container mount, never in git, never printed. Its public half must be listed in estate_ops/licensing/keys.py.

`issue` / `renew` sign the licence, keep a copy in ~/estavo-stack/licences/<tenant>/<serial>.json (not secret),
install it in the tenant's site_config.json (`estavo_licence`) when the tenant is on this bench, clear the site's
licence cache, and log the licence in ops/tenants/<tenant>.yaml (`licences:`). Commit the registry change.
"""
import argparse
import datetime as dt
import getpass
import hashlib
import json
import os
import pathlib
import secrets
import subprocess
import sys
import zoneinfo

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "ops"))
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import registry  # noqa: E402
from estate_ops.licensing import core, entitlements  # noqa: E402

KEY_DIR = pathlib.Path(os.environ.get("ESTAVO_LICENCE_KEYS", pathlib.Path.home() / ".config/estavo/licence"))
STACK = pathlib.Path(os.environ.get("ESTAVO_STACK", pathlib.Path.home() / "estavo-stack"))
BENCH = os.environ.get("ESTAVO_BENCH", "billing-main")
STACK_SH = REPO / "ops/stack.sh"


def die(msg: str, code: int = 1):
	print(msg, file=sys.stderr)
	sys.exit(code)


# --- keys ----------------------------------------------------------------------------------------------------

def keygen(kid: str):
	KEY_DIR.mkdir(parents=True, exist_ok=True)
	os.chmod(KEY_DIR, 0o700)
	path = KEY_DIR / f"{kid}.key"
	if path.exists():
		die(f"REFUSED: {path} exists (a signing key is never overwritten)")
	key = Ed25519PrivateKey.generate()
	pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
	fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
	with os.fdopen(fd, "wb") as f:
		f.write(pem)
	print(f"created {path} (mode 600). Back it up offline; it is never printed.")
	print(f"public key, to add to estate_ops/licensing/keys.py:\n    {kid!r}: {core.public_key_b64(key)!r},")


def load_key(kid: str | None):
	keys = sorted(KEY_DIR.glob("*.key")) if KEY_DIR.exists() else []
	if kid:
		keys = [k for k in keys if k.stem == kid]
	if len(keys) != 1:
		die(f"need exactly one signing key{' named ' + kid if kid else ''} in {KEY_DIR} (found {len(keys)}); use --kid or keygen")
	path = keys[0]
	if path.stat().st_mode & 0o077:
		die(f"REFUSED: {path} is readable by others; chmod 600 it")
	return path.stem, serialization.load_pem_private_key(path.read_bytes(), password=None)


# --- the tenant's site -----------------------------------------------------------------------------------------

def tenant(tid: str) -> dict:
	try:
		tenants = registry.load()
	except registry.RegistryError as e:
		die("Registry INVALID:\n  - " + "\n  - ".join(e.problems))
	if tid not in tenants:
		die(f"unknown tenant {tid!r} (not in ops/tenants/)")
	return tenants[tid]


def bench(site: str, *args, capture=False) -> str:
	cmd = [str(STACK_SH), "exec", "-T", "backend", "bench", "--site", site, *args]
	out = subprocess.run(cmd, capture_output=True, text=True)
	if out.returncode != 0:
		die(f"bench {' '.join(args[:2])} failed on {site}:\n{(out.stderr or out.stdout).strip()[-800:]}")
	return out.stdout if capture else ""


def site_today(t: dict) -> dt.date:
	return dt.datetime.now(zoneinfo.ZoneInfo(t["company"]["time_zone"])).date()


def site_status(t: dict) -> dict:
	out = bench(t["site_name"], "execute", "estate_ops.licensing.api.status_for_ops", capture=True)
	line = [x for x in out.strip().splitlines() if x.startswith("{")]
	return json.loads(line[-1]) if line else {}


def install(t: dict, doc: dict):
	if t["bench"] != BENCH:
		print(f"{t['id']} is on bench {t['bench']}, not {BENCH}: copy the licence file there and run `apply`.")
		return False
	bench(t["site_name"], "set-config", "--parse", "estavo_licence", json.dumps(doc, separators=(",", ":")))
	bench(t["site_name"], "execute", "estate_ops.licensing.api.clear_cache")
	return True


# --- issuing -----------------------------------------------------------------------------------------------------

def build(t: dict, *, mode: str, start: dt.date, expiry: dt.date | None, grace_weeks: int, kid: str, issuer: str,
          method: str = "company", fee: dict | None = None) -> dict:
	extra = {"fee": fee} if method == "resident" else {}
	return {**extra,
		"v": core.VERSION, "kid": kid,
		"serial": f"L-{start:%Y%m%d}-{t['short_code']}-{secrets.token_hex(3)}",
		"tenant": t["id"], "site": t["site_name"], "short_code": t["short_code"],
		"method": method, "mode": mode, "start": start.isoformat(),
		"expiry": expiry.isoformat() if expiry else None, "grace_weeks": grace_weeks,
		"issued_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "issuer": issuer,
	}


def guard(t: dict, args, command: str):
	"""A real customer tenant (not `staging: true` in the registry) is licensed only on Gabriel's explicit request:
	--confirm and --requested-by are required, and the requester is logged with the licence."""
	if t.get("staging"):
		args.requested_by = args.requested_by or "staging (automatic)"
		return
	missing = [flag for flag, value in (("--confirm", args.confirm), ("--requested-by", args.requested_by)) if not value]
	if missing:
		die(f"REFUSED: {t['id']} is a customer tenant (not staging): {command} needs {' and '.join(missing)}. "
		    f"Only on an explicit request naming the tenant, mode and period.", 2)


def save_and_log(t: dict, doc: dict, *, installed: bool, requested_by: str):
	p = doc["payload"]
	folder = STACK / "licences" / t["id"]
	folder.mkdir(parents=True, exist_ok=True)
	path = folder / f"{p['serial']}.json"
	path.write_text(json.dumps(doc, indent=1) + "\n")
	digest = hashlib.sha256(core.canonical(doc["payload"]) + doc["sig"].encode()).hexdigest()
	entry = {k: p[k] for k in ("serial", "method", "mode", "start", "expiry", "grace_weeks", "issued_at", "issuer", "kid")}
	entry["sha256"] = digest
	entry["requested_by"] = requested_by
	registry.append_licence(t["id"], entry)
	print(f"licence {p['serial']}: {p['mode']}, {p['start']} to {p['expiry'] or 'no expiry'}, grace {p['grace_weeks']} week(s)")
	print(f"  file: {path}")
	print(f"  installed on {t['site_name']}: {'yes' if installed else 'NO'}")
	print(f"  requested by: {requested_by}")
	print(f"  logged in ops/tenants/{t['id']}.yaml: commit it (git add ops/tenants/{t['id']}.yaml && git commit)")


def issue(args):
	t = tenant(args.tenant)
	guard(t, args, "issue")
	kid, key = load_key(args.kid)
	start = dt.date.fromisoformat(args.start) if args.start else site_today(t)
	if start > site_today(t):
		die("a licence cannot start in the future: it replaces the current one when installed")
	if args.mode == "demo":
		if args.months not in core.DEMO_MONTHS:
			die("--months must be 1, 2 or 3 for a demo")
		expiry = core.add_months(start, args.months)
	elif args.mode == "term":
		args.years = args.years or 1  # the typical term
		if args.years not in core.TERM_YEARS:
			die("--years must be 1 to 5 for a term")
		expiry = core.add_years(start, args.years)
	else:
		expiry = None
	fee = None
	if args.method == "resident":
		if args.mode != "perpetual":
			die("a resident-paid licence has no expiry: use --mode perpetual")
		if (args.fee_percent is None) == (args.fee_fixed_naira is None):
			die("a resident-paid licence needs exactly one of --fee-percent or --fee-fixed-naira")
		fee = {"basis": "percent", "value": args.fee_percent} if args.fee_percent is not None else \
			{"basis": "fixed", "value": int(round(args.fee_fixed_naira * 100))}
		fee["unpaid_days"] = args.unpaid_days
	doc = core.sign(build(t, mode=args.mode, start=start, expiry=expiry, grace_weeks=args.grace_weeks, kid=kid,
	                      issuer=args.issuer, method=args.method, fee=fee), key)
	save_and_log(t, doc, installed=install(t, doc), requested_by=args.requested_by)


def renew(args):
	"""A term licence from today, its years counted from the day after the current expiry when that is later."""
	t = tenant(args.tenant)
	guard(t, args, "renew")
	kid, key = load_key(args.kid)
	today = site_today(t)
	current = site_status(t) if t["bench"] == BENCH else {}
	base = today
	if current.get("valid") and current.get("expiry"):
		base = max(today, dt.date.fromisoformat(current["expiry"]) + dt.timedelta(days=1))
	if args.years not in core.TERM_YEARS:
		die("--years must be 1 to 5")
	expiry = core.add_years(base, args.years)
	grace = args.grace_weeks or current.get("grace_weeks") or 2
	doc = core.sign(build(t, mode="term", start=today, expiry=expiry, grace_weeks=grace, kid=kid, issuer=args.issuer), key)
	save_and_log(t, doc, installed=install(t, doc), requested_by=args.requested_by)


def apply(args):
	t = tenant(args.tenant)
	doc = json.loads(pathlib.Path(args.file).read_text())
	from estate_ops.licensing import keys
	core.verify(doc, keys.PUBLIC_KEYS, site=t["site_name"])
	if not install(t, doc):
		die("not on this bench")
	print(f"installed {doc['payload']['serial']} on {t['site_name']}")


def ensure(args):
	t = tenant(args.tenant)
	current = site_status(t)
	if current.get("valid"):
		print(f"licence OK: {current.get('mode')}, status {current.get('status')}, expiry {current.get('expiry') or 'none'}")
		return
	if not t.get("staging"):
		die(f"REFUSED: {t['id']} has no valid licence ({current.get('reason', 'unknown')}). Issue one first:\n"
		    f"  ops/license.py issue {t['id']} --mode term --years N --grace-weeks N", 2)
	args.mode, args.months, args.years, args.start, args.grace_weeks = "demo", 3, None, None, 1
	args.kid, args.issuer = getattr(args, "kid", None), getattr(args, "issuer", None) or getpass.getuser()
	args.confirm, args.requested_by = False, "provisioning (staging demo)"
	print(f"{t['id']} is a staging tenant without a valid licence: issuing a 3-month demo")
	issue(args)


def sign_entitlements(args):
	"""Sign and install one tenant's entitlements (spec 8.3), for ops/features.py: the grants are the complete list
	the tenant may use. A customer tenant needs --confirm and --requested-by, like a licence."""
	t = tenant(args.tenant)
	guard(t, args, "entitlements")
	grants = sorted({g.strip() for g in args.grants.split(",") if g.strip()})
	kid, key = load_key(args.kid)
	payload = {
		"v": entitlements.VERSION, "type": entitlements.TYPE, "kid": kid,
		"serial": f"E-{dt.date.today():%Y%m%d}-{t['short_code']}-{secrets.token_hex(3)}",
		"tenant": t["id"], "site": t["site_name"], "short_code": t["short_code"], "grants": grants,
		"issued_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "issuer": args.issuer,
	}
	try:
		doc = entitlements.sign(payload, key)
	except entitlements.EntitlementsInvalid as e:
		die(f"REFUSED: {e}")
	folder = STACK / "entitlements" / t["id"]
	folder.mkdir(parents=True, exist_ok=True)
	(folder / f"{payload['serial']}.json").write_text(json.dumps(doc, indent=1) + "\n")
	installed = False
	if t["bench"] == BENCH:
		bench(t["site_name"], "set-config", "--parse", "estavo_entitlements", json.dumps(doc, separators=(",", ":")))
		bench(t["site_name"], "execute", "estate_ops.features.clear_cache")
		installed = True
	digest_ = hashlib.sha256(core.canonical(payload) + doc["sig"].encode()).hexdigest()
	registry.append_entitlements(t["id"], {"serial": payload["serial"], "grants": grants, "issued_at": payload["issued_at"],
		"issuer": args.issuer, "kid": kid, "sha256": digest_, "requested_by": args.requested_by})
	print(json.dumps({"tenant": t["id"], "serial": payload["serial"], "grants": grants, "installed": installed,
		"requested_by": args.requested_by}))


def digest(args):
	"""One line per tenant on this bench within 30 days of expiry, in cut-off, in grace, on hold, or invalid."""
	try:
		tenants = registry.load()
	except registry.RegistryError as e:
		die("Registry INVALID:\n  - " + "\n  - ".join(e.problems))
	lines = []
	for t in tenants.values():
		if t["bench"] != BENCH or t.get("status") != "active":
			continue
		s = site_status(t)
		if not s.get("valid"):
			lines.append(f"{t['id']}: INVALID licence ({s.get('reason')}); hold from {s.get('hold_from')}")
		elif s.get("status") != "active":
			lines.append(f"{t['id']}: {s['status']}, {s.get('mode')} expiry {s.get('expiry')}, hold from {s.get('hold_from')}")
	print("\n".join(lines) or "all licences active")


def show(args):
	t = tenant(args.tenant)
	print(json.dumps(site_status(t), indent=1))


def main(argv=None):
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	sub = ap.add_subparsers(dest="cmd", required=True)
	k = sub.add_parser("keygen")
	k.add_argument("--kid", default=f"estavo-{dt.date.today():%Y}-1")
	for name in ("issue", "renew"):
		p = sub.add_parser(name)
		p.add_argument("tenant")
		p.add_argument("--kid")
		p.add_argument("--issuer", default=getpass.getuser())
		p.add_argument("--grace-weeks", type=int, choices=core.GRACE_WEEKS, default=None if name == "renew" else 2)
		p.add_argument("--method", choices=core.METHODS, default="company")
		p.add_argument("--confirm", action="store_true", help="required for a customer (non-staging) tenant")
		p.add_argument("--requested-by", help="who asked for it; required for a customer (non-staging) tenant")
		p.add_argument("--years", type=int)
		if name == "issue":
			p.add_argument("--fee-percent", type=float, help="resident-paid: the fee as a percentage of the estate contribution")
			p.add_argument("--fee-fixed-naira", type=float, help="resident-paid: a fixed fee per invoice, in naira")
			p.add_argument("--unpaid-days", type=int, default=core.UNPAID_DAYS, help="resident-paid: days after due before an unpaid fee restricts (default 14)")
			p.add_argument("--mode", required=True, choices=core.MODES)
			p.add_argument("--months", type=int)
			p.add_argument("--start", help="YYYY-MM-DD, default today in the tenant's time zone")
	s = sub.add_parser("show")
	s.add_argument("tenant")
	e = sub.add_parser("ensure")
	e.add_argument("tenant")
	e.add_argument("--kid")
	en = sub.add_parser("entitlements", help="sign and install a tenant's entitlements (used by ops/features.py)")
	en.add_argument("tenant")
	en.add_argument("--grants", required=True, help="comma-separated feature keys: the complete list")
	en.add_argument("--kid")
	en.add_argument("--issuer", default=getpass.getuser())
	en.add_argument("--confirm", action="store_true")
	en.add_argument("--requested-by")
	sub.add_parser("digest")
	a = sub.add_parser("apply")
	a.add_argument("tenant")
	a.add_argument("file")
	args = ap.parse_args(argv)
	try:
		{"keygen": lambda a: keygen(a.kid), "issue": issue, "renew": renew, "show": show, "apply": apply, "ensure": ensure,
		 "digest": digest, "entitlements": sign_entitlements}[args.cmd](args)
	except core.LicenceInvalid as e:
		die(f"REFUSED: {e}")


if __name__ == "__main__":
	main()
