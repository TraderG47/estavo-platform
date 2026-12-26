#!/usr/bin/env python3
"""Issue, renew, show and apply ESTAVO licences (spec section 9). Run on the ops host by ESTAVO Master only.

    ops/license.py keygen [--kid estavo-2026-1]
    ops/license.py issue <tenant> --mode demo --months 1|2|3 [--grace-weeks N]
    ops/license.py issue <tenant> --mode term --years 1..5 [--grace-weeks N]
    ops/license.py issue <tenant> --mode perpetual [--grace-weeks N]
    ops/license.py issue <tenant> --plan flow|annual|perpetual --licensed-units N [--term NAME=VALUE ...] [--grace-weeks N]
        the licence-wallet plans (spec-licence-wallet.md section 0): Flow (a prepaid subscription credit, no expiry), Annual (a
        12 or 24 month term, --term term_months=24) and Own (perpetual with yearly maintenance). The terms start from the built-in
        defaults and the platform file's `licence_defaults` (a staging tenant may use them). A customer tenant needs
        `billing_approval` (approver, date, document) in its registry file first, and every price of the plan given with --term and above
        zero: the command refuses an unset or zero price for a customer.
    ops/license.py renew <tenant> --years 1..5 [--grace-weeks N]
    ops/license.py renew-paid [--dry-run]     renew every client whose Annual renewal or Own maintenance invoice has been paid (registry: licence_auto_renew: true)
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
	bench(t["site_name"], "set-config", "--parse", "estavo_licence", licence_literal(doc))
	bench(t["site_name"], "execute", "estate_ops.licensing.api.clear_cache")
	return True


# --- issuing -----------------------------------------------------------------------------------------------------

def build(t: dict, *, mode: str, start: dt.date, expiry: dt.date | None, grace_weeks: int, kid: str, issuer: str,
          plan: str | None = None, terms: dict | None = None) -> dict:
	payload = {
		"v": core.VERSION, "kid": kid,
		"serial": f"L-{start:%Y%m%d}-{t['short_code']}-{secrets.token_hex(3)}",
		"tenant": t["id"], "site": t["site_name"], "short_code": t["short_code"],
		"method": "company", "mode": mode, "start": start.isoformat(),
		"expiry": expiry.isoformat() if expiry else None, "grace_weeks": grace_weeks,
		"issued_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "issuer": issuer,
	}
	if plan:
		payload["plan"], payload["terms"] = plan, terms
	return payload


def parse_terms(items) -> dict:
	"""--term name=value (value a number, or text): the Master's own figures for a plan."""
	out = {}
	for item in items or []:
		name, sep, raw = item.partition("=")
		if not sep or not name.strip():
			die(f"--term needs name=value, not {item!r}")
		try:
			out[name.strip()] = json.loads(raw)
		except ValueError:
			out[name.strip()] = raw
	return out


def plan_terms(plan: str, given: dict, licensed_units: int | None, start: dt.date) -> dict:
	"""The plan's terms: core's defaults, then the platform file's `licence_defaults` for the plan, then the Master's --term values."""
	terms = core.default_terms(plan, start)
	terms.update(((registry.load_platform().get("licence_defaults") or {}).get(plan)) or {})
	terms.update(given)
	if licensed_units is not None:
		terms["licensed_units"] = licensed_units
	return terms


def price_terms(plan: str, terms: dict) -> list:
	"""The terms that are the client's price, by plan (and, for Flow, by billing basis): (name, must_be_above_zero)."""
	if plan == "annual":
		return [("annual_price", True)]
	if plan == "perpetual":
		return [("licence_fee", True), ("annual_maintenance", True)]
	basis = terms.get("billing_basis", "per_unit")
	return {"per_unit": [("unit_price", True)], "flat": [("flat_monthly_charge", True)],
	        "percent_of_rent": [("rent_fee_percent", True), ("rent_fee_minimum_per_unit", False)]}.get(basis, [("unit_price", True)])


def require_priced(t: dict, plan: str, given: dict, terms: dict):
	"""A customer's licence carries the price the client approved, never a placeholder or a zero: every price term of the plan must be
	given explicitly with --term (the built-in and platform defaults do not count), and each must be above zero (a rent-fee minimum
	per unit may be an explicit 0). A staging tenant may use the defaults."""
	if t.get("staging"):
		return
	missing = [n for n, _positive in price_terms(plan, {**terms, **given}) if n not in given]
	zero = [n for n, positive in price_terms(plan, {**terms, **given}) if n in given and positive and not _above_zero(given[n])]
	if missing or zero:
		die(f"REFUSED: {t['id']} is a customer tenant: a {plan} licence needs its price set explicitly with --term "
		    f"{', '.join(f'{n}=<amount>' for n in missing + zero)} (placeholder or zero prices are never signed for a client).", 2)


def _above_zero(value) -> bool:
	return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def require_approval(t: dict):
	"""A customer's plan licence needs the client's approval on record (who, when, which document): spec section 2, Q40."""
	if t.get("staging"):
		return
	if not t.get("billing_approval"):
		die(f"REFUSED: {t['id']} has no billing_approval (approver, date, document) in ops/tenants/{t['id']}.yaml: record the client's "
		    "approval of what it will pay before issuing a plan licence.", 2)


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
	if p.get("plan"):
		entry["plan"], entry["licensed_units"] = p["plan"], p["terms"]["licensed_units"]
	registry.append_licence(t["id"], entry)
	print(f"licence {p['serial']}: {p['mode']}, {p['start']} to {p['expiry'] or 'no expiry'}, grace {p['grace_weeks']} week(s)")
	print(f"  file: {path}")
	print(f"  installed on {t['site_name']}: {'yes' if installed else 'NO'}")
	print(f"  requested by: {requested_by}")
	print(f"  logged in ops/tenants/{t['id']}.yaml: commit it (git add ops/tenants/{t['id']}.yaml && git commit)")


def issue(args):
	t = tenant(args.tenant)
	guard(t, args, "issue")
	plan = getattr(args, "plan", None)
	if not plan and not getattr(args, "mode", None):
		die("give --plan (flow | annual | perpetual) or --mode (demo | term | perpetual)", 2)
	if plan and getattr(args, "mode", None) and args.mode != core.PLAN_MODE[plan]:
		die(f"the {plan} plan runs on mode {core.PLAN_MODE[plan]}: leave --mode out", 2)
	if plan:
		require_approval(t)  # before the key is opened
		given_terms = parse_terms(getattr(args, "term", None))
		require_priced(t, plan, given_terms, plan_terms(plan, {}, None, site_today(t)))  # before the key is opened
	kid, key = load_key(args.kid)
	start = dt.date.fromisoformat(args.start) if args.start else site_today(t)
	if start > site_today(t):
		die("a licence cannot start in the future: it replaces the current one when installed")
	terms = None
	if plan:
		given = parse_terms(getattr(args, "term", None))
		terms = plan_terms(plan, given, getattr(args, "licensed_units", None), start)
		args.mode = core.PLAN_MODE[plan]  # the plan decides the schedule
		if plan == "annual":
			expiry = core.add_months(start, terms["term_months"])
			if "prepay_discount_percent" not in given:
				terms["prepay_discount_percent"] = 15 if terms["term_months"] == 24 else 10  # Q52
		else:
			expiry = None
		try:
			core.validate_terms(plan, terms)
		except core.LicenceInvalid as e:
			die(f"REFUSED: {e}", 2)
	elif args.mode == "demo":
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
	doc = core.sign(build(t, mode=args.mode, start=start, expiry=expiry, grace_weeks=args.grace_weeks, kid=kid,
	                      issuer=args.issuer, plan=plan, terms=terms), key)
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


def newest_licence(t: dict) -> dict | None:
	"""The newest genuine licence payload kept for a tenant in ~/estavo-stack/licences/<tenant>/ (copies, not secret)."""
	from estate_ops.licensing import keys

	best = None
	folder = STACK / "licences" / t["id"]
	for f in sorted(folder.glob("*.json")) if folder.exists() else []:
		try:
			found = core.verify(json.loads(f.read_text()), keys.PUBLIC_KEYS, site=t["site_name"])
		except (core.LicenceInvalid, ValueError, OSError):
			continue
		if best is None or str(found.get("issued_at")) > str(best.get("issued_at")):
			best = found
	return best


def plan_renewal(current: dict, request: dict, today: dt.date) -> dict | None:
	"""What a paid renewal or maintenance invoice makes of the tenant's licence, as data (no signing): None to wait.
	Annual: a new term from the day the paid period begins (a licence cannot start in the future, so it waits for that day).
	Own: the maintenance date moves to the end of the paid year, now."""
	plan, terms = current.get("plan"), dict(current.get("terms") or {})
	covers_from = dt.date.fromisoformat(request["covers_from"])
	if plan == "annual" and request["kind"] == "renewal":
		if today < covers_from:
			return None
		start = covers_from
		return {"mode": "term", "start": start, "expiry": core.add_months(start, terms["term_months"]), "plan": plan, "terms": terms}
	if plan == "perpetual" and request["kind"] == "maintenance":
		terms["maintenance_paid_until"] = request["covers_to"]
		return {"mode": "perpetual", "start": dt.date.fromisoformat(current["start"]), "expiry": None, "plan": plan, "terms": terms}
	raise core.LicenceInvalid(f"invoice {request['number']} ({request['kind']}) does not match the {plan} licence")


def alert_ops(subject: str, body: str):
	"""An e-mail from alerts@ to Gabriel (the platform's `estavo_alert_email`), sent through the console site. Never raises: an alert that
	cannot be sent is printed, and the cron's own log keeps it."""
	import console

	site = console.console_site() or next((t["site_name"] for t in registry.load().values() if t["bench"] == BENCH), None)
	print(f"ALERT: {subject}\n{body}")
	if not site:
		return
	out = subprocess.run([str(STACK_SH), "exec", "-T", "backend", "bench", "--site", site, "execute", "estate_ops.licensing.api.send_ops_alert",
	                      "--kwargs", json.dumps({"subject": subject, "body": body})], capture_output=True, text=True)
	if out.returncode != 0:
		print(f"(the alert e-mail could not be sent: {(out.stderr or out.stdout).strip()[-200:]})")


def failure_once(key: str, subject: str, body: str):
	"""A failure alert once per cause, not once an hour: the cause is remembered in the stack's state file until it stops happening."""
	path = STACK / "renew-paid-alerted.json"
	seen = json.loads(path.read_text()) if path.exists() else []
	if key in seen:
		return
	alert_ops(subject, body)
	path.write_text(json.dumps(seen[-100:] + [key]))


def term_text(plan: dict) -> str:
	if plan["plan"] == "perpetual":
		return f"maintenance paid until {plan['terms']['maintenance_paid_until']}"
	return f"{plan['start']} to {plan['expiry']}"


def tell_client(t: dict, plan: dict, request: dict, doc: dict, installed: bool):
	"""The renewal confirmation to the client's Finance Office and President, sent through the client's own site (from billing@). A failure is
	told to Flexsource once and never undoes the renewal."""
	import tenant as tenant_cli

	if not installed:
		return
	until = plan["terms"]["maintenance_paid_until"] if plan["plan"] == "perpetual" else plan["expiry"]
	try:
		tenant_cli.bench_execute(t["site_name"], "estate_ops.licensing.credit.send_renewal_confirmation",
		                         {"kind": plan["plan"], "until": str(until), "invoice": request["number"], "receipt": request.get("receipt_number") or "",
		                          "licence_serial": doc["payload"]["serial"]})
	except (SystemExit, Exception) as e:  # noqa: BLE001
		failure_once(f"confirm:{request['number']}", f"ESTAVO renew-paid: the client was not told of the renewal of {t['id']}",
		             f"The licence of {t['id']} was renewed (invoice {request['number']}) but the confirmation e-mail failed: {str(e)[:300]}")


def renew_paid(args):
	"""Renew the licence of every client whose Annual renewal or Own maintenance invoice has been paid (Gabriel, 24 Dec). Only a tenant with
	`licence_auto_renew: true` in its registry file; the licence is signed here, by this command, the one place that opens the key. Each
	renewal e-mails alerts@ to Gabriel (client, plan, old and new term, invoice); a failure e-mails too."""
	import tenant as tenant_cli

	try:
		waiting = json.loads(tenant_cli.hooks_cli("renewals-due") or "[]")
	except (SystemExit, Exception) as e:  # noqa: BLE001 - the cron must say so when it cannot even look
		failure_once("hooks", "ESTAVO renew-paid: could not read the paid invoices", f"estavo-hooks did not answer `renewals-due`: {str(e)[:300]}")
		return
	tenants = registry.load()
	for request in waiting:
		t = tenants.get(request["client"])
		if not t:
			print(f"{request['number']}: {request['client']} is not in the registry")
			continue
		if not t.get("licence_auto_renew"):
			print(f"{request['number']}: {t['id']} is paid but has no licence_auto_renew in its registry file: renew it by hand")
			continue
		try:
			current = newest_licence(t)
			if not current:
				raise core.LicenceInvalid("no licence on file")
			plan = plan_renewal(current, request, site_today(t))
			if not plan:
				print(f"{request['number']}: {t['id']} renews on {request['covers_from']}")
				continue
			if args.dry_run:
				print(f"{request['number']}: would renew {t['id']} ({plan['plan']}) from {plan['start']} to {plan['expiry'] or 'no expiry'}")
				continue
			kid, key = load_key(None)
			doc = core.sign(build(t, mode=plan["mode"], start=plan["start"], expiry=plan["expiry"], grace_weeks=current.get("grace_weeks") or 2, kid=kid,
			                      issuer="automatic", plan=plan["plan"], terms=plan["terms"]), key)
			installed = install(t, doc)
			save_and_log(t, doc, installed=installed, requested_by=f"automatic: invoice {request['number']} was paid")
			tenant_cli.hooks_cli("renewal-done", request["number"], "--serial", doc["payload"]["serial"])
		except (SystemExit, Exception) as e:  # noqa: BLE001 - one client's failure must not stop the others, and must be told
			failure_once(f"{request['number']}:{type(e).__name__}", f"ESTAVO renew-paid FAILED: {t['id']}, invoice {request['number']}",
			             f"The licence of {t['id']} was not renewed although invoice {request['number']} is paid: {str(e)[:400] or type(e).__name__}.\n"
			             "Renew it by hand (ops/license.py) or fix the cause; the next run tries again.")
			continue
		old = f"{current['start']} to {current['expiry']}" if current.get("plan") == "annual" else f"maintenance paid until {(current.get('terms') or {}).get('maintenance_paid_until')}"
		tell_client(t, plan, request, doc, installed)
		alert_ops(f"ESTAVO licence renewed: {t['display_name']}",
		          f"Client: {t['display_name']} ({t['id']})\nPlan: {plan['plan']}\nOld term: {old}\nNew term: {term_text(plan)}\n"
		          f"Invoice: {request['number']}\nLicence serial: {doc['payload']['serial']}\nInstalled on the site: {'yes' if installed else 'NO - apply the file by hand'}")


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


def payment_alerts() -> int:
	"""Open payment alerts in estavo-hooks' ledger; 0 when the stack is not reachable (the digest never fails because of it)."""
	import subprocess
	try:
		out = subprocess.run([str(REPO / "ops/stack.sh"), "exec", "-T", "hooks", "/home/frappe/frappe-bench/env/bin/python", "-c",
		                      "import sys; sys.path.insert(0, '/home/frappe/frappe-bench/apps/estate_ops/services/hooks'); "
		                      "from estavo_hooks.cli import main; main(sys.argv[1:])", "alerts"], capture_output=True, text=True, timeout=60)
		return len(json.loads(out.stdout)) if out.returncode == 0 else 0
	except Exception:
		return 0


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
		bench(t["site_name"], "set-config", "--parse", "estavo_entitlements", licence_literal(doc))  # a Python literal: `bench --parse` reads null and booleans as names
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
	alerts = payment_alerts()
	if alerts:
		lines.append(f"payments: {alerts} open alert(s): a payment's split or environment did not match its tenant (ops/tenant.py payment-alerts)")
	print("\n".join(lines) or "all licences active")


def show(args):
	t = tenant(args.tenant)
	print(json.dumps(site_status(t), indent=1))


MASTER_KEY_DIR = pathlib.Path(os.environ.get("ESTAVO_MASTER_KEYS", pathlib.Path.home() / ".config/estavo/master"))


def licence_literal(doc: dict) -> str:
	"""What `bench set-config --parse` reads: a Python literal (it uses ast.literal_eval), not JSON. JSON's null, true and false are
	not literals there, and a Flow licence carries nulls (found in the 25 Dec onboarding dry run)."""
	import ast

	text = repr(doc)
	assert ast.literal_eval(text) == doc
	return text


def key_archive(dirs: dict) -> bytes:
	"""A tar (in memory only) of every regular file in the key directories, under the name of each directory (licence/, master/)."""
	import io
	import tarfile

	buf = io.BytesIO()
	with tarfile.open(fileobj=buf, mode="w") as tar:
		for label, d in dirs.items():
			for f in sorted(pathlib.Path(d).glob("*")) if pathlib.Path(d).is_dir() else []:
				if f.is_file():
					info = tar.gettarinfo(str(f), arcname=f"{label}/{f.name}")
					info.uid = info.gid = 0
					info.uname = info.gname = ""
					with open(f, "rb") as fh:
						tar.addfile(info, fh)
	return buf.getvalue()


def backup_keys(args):
	"""The signing keys (licence and Master link), encrypted with age to the backup recipient, written to stdout. The plain keys
	exist only in memory and are never printed; the output is ciphertext, so it refuses to write to a terminal."""
	import backup

	if sys.stdout.isatty():
		die("REFUSED: the output is the encrypted archive: redirect it, e.g. ops/license.py backup-keys > estavo-keys-$(date +%F).tar.age")
	data = key_archive({"licence": KEY_DIR, "master": MASTER_KEY_DIR})
	if not data.strip(b"\0"):
		die("no key files found")
	enc = subprocess.run([backup.age_bin(), "-e", *[x for r in backup.recipients() for x in ("-r", r)]], input=data, capture_output=True)
	if enc.returncode or not enc.stdout.startswith(backup.AGE_HEADER):
		die("encryption failed; nothing written")
	sys.stdout.buffer.write(enc.stdout)
	sys.stdout.buffer.flush()
	print("keys encrypted to the backup recipient; archive holds licence/ and master/ key files", file=sys.stderr)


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
			p.add_argument("--mode", choices=core.MODES, help="not with --plan: the plan decides it")
			p.add_argument("--plan", choices=core.PLANS, help="flow | annual | perpetual (Own): licence wallet spec section 0")
			p.add_argument("--licensed-units", type=int, help="the units agreed with the client (a minimum, never a ceiling)")
			p.add_argument("--term", action="append", metavar="NAME=VALUE", help="a plan term, repeatable (core.PLAN_TERMS)")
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
	sub.add_parser("backup-keys", help="the licence and Master link keys, age-encrypted to the backup key, on stdout")
	rp = sub.add_parser("renew-paid")
	rp.add_argument("--dry-run", action="store_true", help="say what would be renewed and sign nothing")
	a = sub.add_parser("apply")
	a.add_argument("tenant")
	a.add_argument("file")
	args = ap.parse_args(argv)
	try:
		{"keygen": lambda a: keygen(a.kid), "issue": issue, "renew": renew, "show": show, "apply": apply, "ensure": ensure,
		 "digest": digest, "renew-paid": renew_paid, "backup-keys": backup_keys, "entitlements": sign_entitlements}[args.cmd](args)
	except core.LicenceInvalid as e:
		die(f"REFUSED: {e}")


if __name__ == "__main__":
	main()
