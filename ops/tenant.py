#!/usr/bin/env python3
"""Tenant actions of ESTAVO Master on the ops host (spec sections 6 and 10), until the Master console exists.

    ops/tenant.py create-estate-president <tenant> --email E --name "Full Name" [--additional]
    ops/tenant.py create-estate-admin <tenant> --email E --name "Full Name" [--additional]
    ops/tenant.py hooks-credential <tenant> [--rotate]      the site's credential for estavo-hooks (never printed)
    ops/tenant.py paystack-subaccount create <tenant> --business-name N --bank-code C --account-number A
    ops/tenant.py paystack-subaccount refresh|status <tenant>
    ops/tenant.py paystack-subaccount set <tenant> --code ACCT_x [--verified]
    ops/tenant.py whatsapp <tenant> [--token-file F] [--rotate-verify]   the number's credentials (never printed)
    ops/tenant.py lock-prefixes                             mark prefix_locked: true on every tenant that has been paid
    ops/tenant.py whatsapp-assign <tenant> --phone-number-id ID --phone-number +234... --waba flexsource|estate
                  [--waba-id W] [--test-number | --staging-real-number --note N] --requested-by WHO --reason WHY [--confirm]
    ops/tenant.py whatsapp-release <tenant> --requested-by WHO --reason WHY
    ops/tenant.py whatsapp-transfer <from> <to> --requested-by WHO --reason WHY

The person gets an e-mail to set their password. A second President or Administrator needs --additional. Each action is
written to the site's Master Action Log. The Paystack subaccount lives in estavo-hooks' ledger; Paystack holds a new
subaccount's first payout until it is verified on Flexsource's dashboard, and live payments stay off until then (spec 6).
`whatsapp` asks for the tenant's access token (or reads it from --token-file), keeps a verify token for the tenant in
estavo-hooks, and installs both with the Meta app secret (secrets/hooks/whatsapp_app_secret) in the site's site_config,
where estate users cannot see or change them. The number itself comes from the registry (spec 5).

A WhatsApp number belongs to one tenant platform-wide: its phone_number_id and its phone number (E.164) are each unique
across every tenant file, on every host, whatever the WABA. Numbers change hands only through whatsapp-assign,
whatsapp-release and whatsapp-transfer, which write who, when and why into the tenant files (whatsapp_log; a transfer
into both) and keep released numbers in ops/platform.yaml (whatsapp_released). A released number goes to a tenant
again only with --confirm, so an old estate's residents are not written to by a new one by mistake. Commit
ops/tenants/ and ops/platform.yaml afterwards."""
import argparse
import datetime
import json
import os
import pathlib
import secrets
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
STACK = pathlib.Path(os.environ.get("ESTAVO_STACK", pathlib.Path.home() / "estavo-stack"))
sys.path.insert(0, str(REPO / "ops"))
import registry  # noqa: E402

ROLE = {"create-estate-president": "Estate President", "create-estate-admin": "Estate Administrator"}


def die(msg, code=1):
	print(msg, file=sys.stderr)
	sys.exit(code)


def bench_execute(site: str, method: str, kwargs: dict) -> str:
	cmd = [str(REPO / "ops/stack.sh"), "exec", "-T", "backend", "bench", "--site", site, "execute", method,
	       "--kwargs", json.dumps(kwargs)]
	out = subprocess.run(cmd, capture_output=True, text=True)
	if out.returncode != 0:
		die(f"{method} failed on {site}:\n{(out.stderr or out.stdout).strip()[-800:]}")
	return out.stdout


def stack(*args, capture=True) -> str:
	out = subprocess.run([str(REPO / "ops/stack.sh"), *args], capture_output=capture, text=True)
	if out.returncode != 0:
		die(f"ops/stack.sh {args[0]} failed:\n{((out.stderr or '') + (out.stdout or '')).strip()[-800:]}")
	return out.stdout or ""


def write_secret(path: pathlib.Path, value: str):
	path.parent.mkdir(parents=True, exist_ok=True)
	tmp = path.with_suffix(path.suffix + ".new")
	fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
	with os.fdopen(fd, "w") as f:
		f.write(value)
	os.replace(tmp, path)


def hooks_credential(t, rotate: bool):
	"""One random token per site: estavo-hooks reads it from secrets/hooks/sites/<site>.token, the site from its
	site_config (copied from secrets/sites/<site>.hooks-token, which the backend mounts read-only). Never printed."""
	site = t["site_name"]
	hooks_file = STACK / "secrets/hooks/sites" / f"{site}.token"
	site_file = STACK / "secrets/sites" / f"{site}.hooks-token"
	if hooks_file.exists() and not rotate:
		token = hooks_file.read_text().strip()
	else:
		token = secrets.token_urlsafe(36)
		write_secret(hooks_file, token)
	write_secret(site_file, token)
	os.chmod(site_file, 0o640)  # the backend reads it as uid 1000 through the read-only mount
	bench_execute(site, "estate_ops.payments.hooks_client.install_token", {})
	print(json.dumps({"tenant": t["id"], "site": site, "credential": "installed" if not rotate else "rotated"}))


def whatsapp_credentials(t, token_file: str | None, rotate_verify: bool):
	"""The tenant's WhatsApp credentials (spec 5), never printed: the access token from the prompt or a file, a verify
	token of the tenant's own (estavo-hooks accepts it for Meta's subscription check) and the Meta app secret, copied
	to the site through secrets/sites/<site>.whatsapp.json (read-only mount) by a bench command."""
	import getpass

	if not (t.get("whatsapp") or {}).get("phone_number_id"):
		die(f"{t['id']} has no WhatsApp number in the registry: it is email-only (spec 5)")
	app_secret_file = STACK / "secrets/hooks/whatsapp_app_secret"
	if not app_secret_file.exists():
		die(f"put the Meta app secret in {app_secret_file} (mode 600) first")
	if token_file:
		token = pathlib.Path(token_file).read_text().strip()
	else:
		token = getpass.getpass(f"WhatsApp access token for {t['id']} (not shown): ").strip()
	if len(token) < 20:
		die("that does not look like an access token")
	verify_file = STACK / "secrets/hooks/whatsapp" / f"{t['id']}.verify_token"
	verify_state = "kept" if verify_file.exists() and not rotate_verify else "rotated" if verify_file.exists() else "created"
	if verify_state == "kept":
		verify = verify_file.read_text().strip()
	else:
		verify = secrets.token_urlsafe(32)
		write_secret(verify_file, verify)
	site_file = STACK / "secrets/sites" / f"{t['site_name']}.whatsapp.json"
	write_secret(site_file, json.dumps({"access_token": token, "verify_token": verify,
		"app_secret": app_secret_file.read_text().strip()}))
	os.chmod(site_file, 0o640)  # the backend reads it as uid 1000 through the read-only mount
	bench_execute(t["site_name"], "estate_ops.whatsapp.channel.install_credentials", {})
	print(json.dumps({"tenant": t["id"], "site": t["site_name"], "whatsapp": "credentials installed",
		"verify_token": verify_state}))


def hooks_cli(*args) -> str:
	return stack("exec", "-T", "hooks", "/home/frappe/frappe-bench/env/bin/python", "-c",
	             "import sys; sys.path.insert(0, '/home/frappe/frappe-bench/apps/estate_ops/services/hooks'); "
	             "from estavo_hooks.cli import main; main(sys.argv[1:])", *args)


def lock_prefixes(tenants: dict):
	"""prefix_locked: true on every tenant estavo-hooks has recorded a payment for (spec 6). Commit the change."""
	changed = []
	for tid, t in tenants.items():
		if t.get("prefix_locked") or (t.get("payments") or {}).get("provider") != "paystack":
			continue
		totals = json.loads(hooks_cli("statement", tid))
		if int(totals.get("n") or 0) > 0:
			path = REPO / "ops/tenants" / f"{tid}.yaml"
			text = path.read_text()
			if "\nprefix_locked:" not in text:
				path.write_text(text.rstrip("\n") + "\nprefix_locked: true      # paid: the prefix is permanent (spec 6)\n")
				changed.append(tid)
	print(json.dumps({"locked": changed}))
	if changed:
		print("commit ops/tenants/ to make the lock permanent", file=sys.stderr)


# -- WhatsApp numbers: one tenant each, moved only by these commands -------------------------------------------------

WA_KEYS = ("phone_number_id", "phone_number", "waba", "waba_id", "test_number", "staging_real_number", "note")
WA_LOG_HEADER = "whatsapp_log:   # written by ops/tenant.py: every assignment, release and transfer of the number. Never edit by hand."
RELEASED_HEADER = "whatsapp_released:   # written by ops/tenant.py whatsapp-release: numbers given up, oldest first. Never edit by hand."
WA_LOG_ORDER = ("at", "event", "phone_number", "phone_number_id", "other_tenant", "reuse_confirmed", "by", "reason")


def _now() -> str:
	return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _wa_block(wa: dict) -> str:
	rows = [f"  {k}: {json.dumps(wa[k])}" for k in WA_KEYS if wa.get(k) not in (None, "", False)]
	return "whatsapp:\n" + "\n".join(rows) + "\n" if rows else "whatsapp: {}   # no number: email-only (spec 5)\n"


class _Files:
	"""Edits to tenant and platform files, validated together, all undone if the registry would become invalid."""

	def __init__(self, tenants_dir, platform_path):
		self.dir, self.platform, self.before = pathlib.Path(tenants_dir), pathlib.Path(platform_path), {}

	def path(self, tid):
		return self.dir / f"{tid}.yaml"

	def edit(self, path, fn):
		self.before.setdefault(path, path.read_text() if path.exists() else None)
		path.write_text(fn(path.read_text() if path.exists() else ""))

	def set_wa(self, tid, wa):
		self.edit(self.path(tid), lambda text: registry.set_section(text, "whatsapp", _wa_block(wa)))

	def log(self, tid, entry):
		self.edit(self.path(tid), lambda text: registry.append_to_list_section(text, "whatsapp_log", WA_LOG_HEADER,
			registry.flow(entry, WA_LOG_ORDER)))

	def released(self, entry):
		self.edit(self.platform, lambda text: registry.append_to_list_section(text, "whatsapp_released", RELEASED_HEADER,
			registry.flow(entry, ("at", "tenant", "phone_number", "phone_number_id", "by", "reason"))))

	def commit(self, committed=None):
		try:
			return registry.load(self.dir, self.platform, committed=committed)
		except registry.RegistryError as e:
			for path, text in self.before.items():
				path.unlink() if text is None else path.write_text(text)
			die("REFUSED, nothing changed:\n" + "\n".join(e.problems))


def _owner(tenants, number_id, number):
	ref = {"phone_number_id": number_id, "phone_number": number}
	return [tid for tid, t in tenants.items() if (t.get("whatsapp") or {}).get("phone_number_id") and registry._same_number(t["whatsapp"], ref)]


def wa_assign(tid, number_id, number, waba, by, reason, waba_id=None, test_number=False, staging_real_number=False, note=None,
              confirm=False, tenants_dir=registry.TENANTS, platform_path=registry.PLATFORM, committed=None) -> dict:
	tenants = registry.load(tenants_dir, platform_path, committed=committed)
	if tid not in tenants:
		die(f"unknown tenant {tid!r}")
	number_id, number = str(number_id).strip(), registry.normalise_number(number)
	if not (registry.DIGITS.match(number_id) and registry.E164.match(number)):
		die("--phone-number-id must be Meta's numeric id and --phone-number E.164 (+2347070000939)")
	if (tenants[tid].get("whatsapp") or {}).get("phone_number_id"):
		die(f"REFUSED: {tid} already has WhatsApp number {tenants[tid]['whatsapp'].get('phone_number')}: release or transfer it first")
	owners = _owner(tenants, number_id, number)
	if owners:
		die(f"REFUSED: {number} / {number_id} belongs to {', '.join(owners)} (one tenant per number, platform-wide); "
		    "to move it use whatsapp-transfer")
	ref = {"phone_number_id": number_id, "phone_number": number}
	released = [e for e in registry.released_numbers(registry.load_platform(platform_path)) if registry._same_number(e, ref)]
	if released and not confirm:
		last = released[-1]
		die(f"REFUSED: {number} was released by {last.get('tenant')} on {last.get('at')} ({last.get('reason')}). Its old residents "
		    "may still write to it; assign it again only with --confirm")
	f = _Files(tenants_dir, platform_path)
	f.set_wa(tid, {"phone_number_id": number_id, "phone_number": number, "waba": waba, "waba_id": waba_id,
	               "test_number": test_number, "staging_real_number": staging_real_number, "note": note})
	entry = {"at": _now(), "event": "assigned", "phone_number": number, "phone_number_id": number_id, "by": by, "reason": reason}
	if released:
		entry["reuse_confirmed"] = True
	f.log(tid, entry)
	f.commit(committed)
	return {"tenant": tid, "whatsapp": number, "phone_number_id": number_id, "reused": bool(released)}


def wa_release(tid, by, reason, tenants_dir=registry.TENANTS, platform_path=registry.PLATFORM, committed=None) -> dict:
	tenants = registry.load(tenants_dir, platform_path, committed=committed)
	wa = (tenants.get(tid) or die(f"unknown tenant {tid!r}")).get("whatsapp") or {}
	if not wa.get("phone_number_id"):
		die(f"{tid} has no WhatsApp number")
	at = _now()
	f = _Files(tenants_dir, platform_path)
	f.set_wa(tid, {})
	f.log(tid, {"at": at, "event": "released", "phone_number": wa.get("phone_number"), "phone_number_id": wa["phone_number_id"],
	            "by": by, "reason": reason})
	f.released({"at": at, "tenant": tid, "phone_number": wa.get("phone_number"), "phone_number_id": wa["phone_number_id"],
	            "by": by, "reason": reason})
	f.commit(committed)
	return {"tenant": tid, "released": wa.get("phone_number")}


def wa_transfer(src, dst, by, reason, tenants_dir=registry.TENANTS, platform_path=registry.PLATFORM, committed=None) -> dict:
	tenants = registry.load(tenants_dir, platform_path, committed=committed)
	for tid in (src, dst):
		if tid not in tenants:
			die(f"unknown tenant {tid!r}")
	if src == dst:
		die("from and to are the same tenant")
	wa = dict(tenants[src].get("whatsapp") or {})
	if not wa.get("phone_number_id"):
		die(f"{src} has no WhatsApp number to transfer")
	if (tenants[dst].get("whatsapp") or {}).get("phone_number_id"):
		die(f"REFUSED: {dst} already has a WhatsApp number: release it first")
	if wa.get("test_number") and not tenants[dst].get("staging"):
		die("REFUSED: Meta's test number never goes to a customer tenant")
	new = {k: wa.get(k) for k in ("phone_number_id", "phone_number", "waba", "waba_id")}
	if tenants[dst].get("staging"):  # a real number on staging stays a recorded exception
		new.update(test_number=wa.get("test_number"), staging_real_number=not wa.get("test_number"),
		           note=None if wa.get("test_number") else f"transferred from {src}: {reason}")
	at = _now()
	f = _Files(tenants_dir, platform_path)
	f.set_wa(src, {})
	f.set_wa(dst, new)
	common = {"phone_number": wa.get("phone_number"), "phone_number_id": wa["phone_number_id"], "by": by, "reason": reason}
	f.log(src, {"at": at, "event": "transferred_out", "other_tenant": dst, **common})
	f.log(dst, {"at": at, "event": "transferred_in", "other_tenant": src, **common})
	f.commit(committed)
	return {"from": src, "to": dst, "whatsapp": wa.get("phone_number")}


def main(argv=None):
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	sub = ap.add_subparsers(dest="cmd", required=True)
	for name in ROLE:
		p = sub.add_parser(name)
		p.add_argument("tenant")
		p.add_argument("--email", required=True)
		p.add_argument("--name", required=True)
		p.add_argument("--additional", action="store_true")
	h = sub.add_parser("hooks-credential")
	h.add_argument("tenant")
	h.add_argument("--rotate", action="store_true")
	ps = sub.add_parser("paystack-subaccount")
	ps.add_argument("action", choices=["create", "refresh", "status", "set"])
	ps.add_argument("tenant")
	ps.add_argument("--business-name")
	ps.add_argument("--bank-code")
	ps.add_argument("--account-number")
	ps.add_argument("--code")
	ps.add_argument("--verified", action="store_true")
	w = sub.add_parser("whatsapp")
	w.add_argument("tenant")
	w.add_argument("--token-file")
	w.add_argument("--rotate-verify", action="store_true")
	sub.add_parser("lock-prefixes")
	wa = sub.add_parser("whatsapp-assign")
	wa.add_argument("tenant")
	wa.add_argument("--phone-number-id", required=True)
	wa.add_argument("--phone-number", required=True)
	wa.add_argument("--waba", required=True, choices=registry.WABA_OWNERS)
	wa.add_argument("--waba-id")
	wa.add_argument("--test-number", action="store_true")
	wa.add_argument("--staging-real-number", action="store_true")
	wa.add_argument("--note")
	wa.add_argument("--confirm", action="store_true", help="assign a number that another tenant released")
	wr = sub.add_parser("whatsapp-release")
	wr.add_argument("tenant")
	wt = sub.add_parser("whatsapp-transfer")
	wt.add_argument("tenant", metavar="from")
	wt.add_argument("to")
	for q in (wa, wr, wt):
		q.add_argument("--requested-by", required=True)
		q.add_argument("--reason", required=True)
	args = ap.parse_args(argv)
	if args.cmd == "whatsapp-assign":
		return print(json.dumps(wa_assign(args.tenant, args.phone_number_id, args.phone_number, args.waba, args.requested_by, args.reason,
			waba_id=args.waba_id, test_number=args.test_number, staging_real_number=args.staging_real_number, note=args.note,
			confirm=args.confirm)))
	if args.cmd == "whatsapp-release":
		return print(json.dumps(wa_release(args.tenant, args.requested_by, args.reason)))
	if args.cmd == "whatsapp-transfer":
		return print(json.dumps(wa_transfer(args.tenant, args.to, args.requested_by, args.reason)))
	tenants = registry.load()
	if args.cmd == "lock-prefixes":
		return lock_prefixes(tenants)
	if args.tenant not in tenants:
		die(f"unknown tenant {args.tenant!r}")
	t = tenants[args.tenant]
	if args.cmd == "hooks-credential":
		return hooks_credential(t, args.rotate)
	if args.cmd == "whatsapp":
		return whatsapp_credentials(t, args.token_file, args.rotate_verify)
	if args.cmd == "paystack-subaccount":
		if args.action == "create":
			if not (args.business_name and args.bank_code and args.account_number):
				die("create needs --business-name, --bank-code and --account-number")
			print(hooks_cli("subaccount-create", t["id"], "--business-name", args.business_name, "--bank-code", args.bank_code,
			                "--account-number", args.account_number).strip())
		elif args.action == "set":
			if not args.code:
				die("set needs --code")
			print(hooks_cli("subaccount-set", t["id"], "--code", args.code, *(["--verified"] if args.verified else [])).strip())
		elif args.action == "refresh":
			print(hooks_cli("subaccount-refresh", t["id"]).strip())
		else:
			print(json.dumps(json.loads(hooks_cli("status"))["tenants"].get(t["id"], {}), indent=1))
		return None
	out = bench_execute(t["site_name"], "estate_ops.onboarding_people.create_json",
	                    {"role": ROLE[args.cmd], "email": args.email, "full_name": args.name, "company": t["company"]["name"],
	                     "additional": int(args.additional)})
	line = [x for x in out.splitlines() if x.startswith("{")]
	print(line[-1] if line else out.strip())


if __name__ == "__main__":
	main()
