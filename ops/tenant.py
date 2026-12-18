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

The person gets an e-mail to set their password. A second President or Administrator needs --additional. Each action is
written to the site's Master Action Log. The Paystack subaccount lives in estavo-hooks' ledger; Paystack holds a new
subaccount's first payout until it is verified on Flexsource's dashboard, and live payments stay off until then (spec 6).
`whatsapp` asks for the tenant's access token (or reads it from --token-file), keeps a verify token for the tenant in
estavo-hooks, and installs both with the Meta app secret (secrets/hooks/whatsapp_app_secret) in the site's site_config,
where estate users cannot see or change them. The number itself comes from the registry (spec 5)."""
import argparse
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
	args = ap.parse_args(argv)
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
