#!/usr/bin/env python3
"""Tenant actions of ESTAVO Master on the ops host (spec sections 6 and 10), until the Master console exists.

    ops/tenant.py create-estate-president <tenant> --email E --name "Full Name" [--additional]
    ops/tenant.py create-estate-admin <tenant> --email E --name "Full Name" [--additional]
    ops/tenant.py reset-link <tenant> --email E [--lan]     a one-time password-reset link (no e-mail; staff only)
    ops/tenant.py hooks-credential <tenant> [--rotate]      the site's credential for estavo-hooks (never printed)
    ops/tenant.py page-links <tenant> --out <file> [--seed]  real guest links (pay, notice, rent registration, rent review, renewal offer, quit notice, exit certificate) for ops/clickthrough.sh; staging only, written to the file, never printed
    ops/tenant.py new-client <id> --name N --code ABC --type estate|rental --site HOST [--provision]   a new client's registry file (a real client, on Paystack test) and, with --provision, its site
    ops/tenant.py training-site <tenant>                    a practice copy of a client for staff training (<tenant>-training: made-up data, test payments, notifications off, reset nightly)
    ops/tenant.py training-reset <tenant>|--all             put a practice site back to its reference copy (the nightly cron runs --all)
    ops/tenant.py training-remove <tenant> --confirm SITE   drop a practice site (type its full site name) and remove its registry file
    ops/tenant.py netavo-connect <tenant> --base-url URL --client-id ID --secret-file F [--mode sandbox|live]   Flexsource connects a client to NETAVO (the secret is read from the file, never printed)
    ops/tenant.py netavo-webhook <tenant> --connection-id ID --secret-file F | --end-overlap   Flexsource sets a client's NETAVO webhook for estavo-hooks (secret from a file, never printed)
    ops/tenant.py netavo-pause <tenant> on|off      the Master's kill switch for a client's NETAVO holds (releases still go through)
    ops/tenant.py check-account <tenant> [--rotate]         the staging tenant's sign-in for ops/check_stack.sh and ops/clickthrough.sh (never printed; refused on a customer tenant)
    ops/tenant.py paystack-subaccount create <tenant> --business-name N --bank-code C --account-number A [--confirm-name NAME]
        (first without --confirm-name: the bank says who holds the account, nothing is created; then with it)
    ops/tenant.py paystack-subaccount refresh|status|history <tenant>
    ops/tenant.py paystack-subaccount set <tenant> --code ACCT_x --reason R [--verified]
    ops/tenant.py paystack-subaccount disable|enable <tenant> --reason R     the estate's split: a disabled one stops collections
    ops/tenant.py payment-alerts [--ack N --note TEXT]                       payments whose split or environment did not match
    ops/tenant.py platform-settings                         Flexsource's VAT settings and tax number: in force now, and the history
    ops/tenant.py platform-setting <key> <value> --reason R [--effective YYYY-MM-DD]   change one (vat_registered, prices_include_vat,
        vat_rate, flexsource_tax_id, bank_name, bank_account_name, bank_account_number, and Meta's price per message wa_rate_utility|authentication|
        marketing|service in naira); applies from next month at the earliest, never to issued
        invoices; the tax number and the bank details from the day set (they are only shown)
    ops/tenant.py wa-usage <tenant> YYYY-MM                  a month's WhatsApp usage and what it costs, from the status events (nothing is posted)
    ops/tenant.py statements [tenant] | platform-ledger YYYY-MM   issued statements and invoices; Flexsource's books for a month
    ops/tenant.py invoice-paid <FLX-number> --reference R    record the transfer for an Annual renewal or Own maintenance invoice
    ops/tenant.py wallet <tenant>                           the client's licence credit: balance, activation, entries (internal name: wallet)
    ops/tenant.py wallet-credit <tenant> --category C --amount NAIRA --reason R [--reference REF]    onboarding_prepayment, topup (a bank transfer),
        refund_reversal, adjustment; logged with your user name
    ops/tenant.py wallet-debit <tenant> --category adjustment --amount NAIRA --reason R               the only debit made by hand
    ops/tenant.py paystack-reconcile <tenant> --since YYYY-MM-DD [--apply]   after a restore: Paystack payments the ledger does not have
    ops/tenant.py staff-2fa <tenant> on|off                 staff two-factor (authenticator app) for the Estate President, Administrator and Finance Office; new real tenants have it on
    ops/tenant.py staff-2fa-reset <tenant> --email E --reason R   reset one staff member's authenticator (a lost phone) after the identity checks in A11; logged, e-mails the person and the Estate Presidents, prints nothing secret
    ops/tenant.py maintenance <tenant> on|off               freeze a site (maintenance mode) for a restore, and unfreeze it
    ops/tenant.py whatsapp <tenant> [--token-file F] [--rotate-verify]   the number's credentials (never printed)
    ops/tenant.py whatsapp-assign <tenant> --phone-number-id ID --phone-number +234... --waba flexsource|estate
                  [--waba-id W] [--test-number | --staging-real-number --note N] --requested-by WHO --reason WHY [--confirm]
    ops/tenant.py whatsapp-release <tenant> --requested-by WHO --reason WHY
    ops/tenant.py whatsapp-transfer <from> <to> --requested-by WHO --reason WHY
    ops/tenant.py lock-prefixes                             mark prefix_locked: true on every tenant that has been paid
    ops/tenant.py paystack-key test|live                    store estavo-hooks' Paystack key (asked without echo, never printed)
    ops/tenant.py paystack-key migrate                      move phase 3's paystack_secret_key to paystack-test.env (test keys only)
    ops/tenant.py paystack-environment <tenant> test|live --confirm --requested-by "<who asked>"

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
import datetime as dt
import getpass
import json
import os
import pathlib
import re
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


ID_RE = re.compile(r"^[a-z][a-z0-9-]{2,30}$")
SITE_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{3,80}\.[a-z]{2,}$")


def new_client(tid: str, name: str, code: str, tenant_type: str, site: str, requested_by: str = "", provision: bool = False, tenants_dir=None, run=None) -> dict:
	"""A new client's registry file, written in the shape of the others: a REAL client (not staging), active, on Paystack TEST (every client stays on test until Gabriel names it live, after the
	KYC), no WhatsApp number, no licence (a licence is a separate, confirmed step). Refused when the id, site or prefix is already taken or the registry would not validate. Never deletes or
	overwrites a file. With `provision`, the site is made by ops/provision_tenant.sh (idempotent)."""
	tenants_dir = pathlib.Path(tenants_dir or REPO / "ops/tenants")
	if not ID_RE.match(tid):
		raise SystemExit("the id is lower-case letters, digits and hyphens, starting with a letter (3-31 characters)")
	if not SITE_RE.match(site):
		raise SystemExit("the site name must be a host name, e.g. client.flexsourceltd.com")
	path = tenants_dir / f"{tid}.yaml"
	if path.exists():
		raise SystemExit(f"{tid} already exists: a client file is never overwritten")
	text = "\n".join([f"# A real client, made by the console's New client on {datetime.date.today()} (requested by {requested_by or 'the ops host'}). On Paystack TEST until Gabriel names it live.",
	                  f"id: {tid}", f"display_name: {json.dumps(name)}", f"short_code: {code}", f"tenant_type: {tenant_type}", "bench: billing-main", f"site_name: {site}", "extra_domains: []",
	                  "status: active", "staging: false", "company:", f"  name: {json.dumps(name)}", "whatsapp:", "  phone_number_id: null", "  waba_id: null",
	                  "payments:", "  provider: paystack", "  environment: test", "backup:", f"  r2_prefix: {tid}", ""])
	path.write_text(text)
	try:
		registry.load(tenants_dir)
	except registry.RegistryError as e:
		path.unlink()  # the file this call made, and nothing else
		raise SystemExit("the registry would not accept it, nothing was written:\n" + str(e))
	out = {"tenant": tid, "file": f"ops/tenants/{tid}.yaml", "committed": False, "next": f"COMMIT ops/tenants/{tid}.yaml TO GIT NOW (check_stack warns until it is committed), then: ops/license.py issue (a separate, confirmed step), ops/stack.sh admin-hosts, the first accounts"}
	if provision:
		result = (run or subprocess.run)([str(REPO / "ops/provision_tenant.sh"), tid], capture_output=True, text=True)
		out["provisioned"] = result.returncode == 0
		if result.returncode != 0:
			out["error"] = (result.stderr or result.stdout)[-400:]
	return out


def netavo_connect(t, base_url: str, client_id: str, secret_file: str, mode: str, scopes: str):
	"""Write the NETAVO connection into the client's site configuration. The secret comes from a file (mode 600, made by Flexsource), goes to the site on standard input of one bench command and
	is never printed or logged. A live connection needs the tenant's registry to be a real client only if Gabriel has named it; this command does not decide that."""
	if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?", base_url) and not base_url.startswith("http://127.0.0.1"):
		die("the base URL is https://host (a plain http address only on this machine)")
	if not re.fullmatch(r"[A-Za-z0-9._-]{3,80}", client_id):
		die("the client id has letters, digits, dots, hyphens and underscores only")
	secret = pathlib.Path(secret_file).read_text().strip()
	if len(secret) < 12:
		die("the secret file holds no usable secret")
	site = t["site_name"]
	for key, value in (("netavo_base_url", base_url), ("netavo_client_id", client_id), ("netavo_mode", mode), ("netavo_scopes", scopes)):
		stack("exec", "-T", "backend", "bench", "--site", site, "set-config", key, value)
	subprocess.run([str(REPO / "ops/stack.sh"), "exec", "-T", "backend", "bash", "-c", f"bench --site {site} set-config netavo_client_secret \"$(cat)\""], input=secret, text=True, capture_output=True, check=True)
	print(f"{t['id']}: connected to NETAVO ({mode}) at {base_url}; the secret is stored on the site and was not printed")


def netavo_webhook(t, connection_id: str, secret_file: str, end_overlap: bool, tenants_dir=None, secrets_dir=None):
	"""The tenant's NETAVO webhook for estavo-hooks: the subscription id goes in the registry (it is not a secret), the signing secret in secrets/hooks/netavo/<id>.secret (mode 600, never printed).
	A new secret for the same id keeps the old one as `.previous`, so hooks accepts both while NETAVO's rotation overlaps; `--end-overlap` removes it once the overlap has ended."""
	secrets_dir = secrets_dir or STACK / "secrets/hooks/netavo"
	if not re.fullmatch(r"[A-Za-z0-9_-]{3,80}", connection_id):
		die("the connection id is the subscription id NETAVO gave: letters, digits, dashes and underscores")
	current, previous = secrets_dir / f"{connection_id}.secret", secrets_dir / f"{connection_id}.previous"
	if end_overlap:
		if previous.exists():
			previous.unlink()
		print(json.dumps({"tenant": t["id"], "connection_id": connection_id, "overlap": "ended"}))
		return
	secret = pathlib.Path(secret_file).read_text().strip()
	if len(secret) < 12:
		die("the secret file holds no usable secret")
	if current.exists() and current.read_text().strip() != secret:
		write_secret(previous, current.read_text().strip())
	write_secret(current, secret)
	path = (tenants_dir or REPO / "ops/tenants") / f"{t['id']}.yaml"
	text = registry.set_section(path.read_text(), "netavo", f"netavo:\n  connection_id: \"{connection_id}\"\n")
	path.write_text(text)
	registry.load(tenants_dir or REPO / "ops/tenants")  # the file must still be accepted; a problem raises
	print(json.dumps({"tenant": t["id"], "connection_id": connection_id, "webhook_url": f"https://hooks.flexsourceltd.com/netavo/webhook/{connection_id}", "registry": f"ops/tenants/{t['id']}.yaml",
	                  "next": "commit the registry file; the secret was stored and not printed"}))


def check_account(t, rotate: bool, checks_dir=None, runner=None):
	"""The tenant's CHECK ACCOUNT, so the automated checks never use a Master link (a Master link alerts alerts@ at every use). Staging tenants only: a customer tenant
	is refused here and by the site. The password is made here, written to secrets/checks/<site>.check (mode 600, a folder the shared backend does not mount) and
	given to the site on standard input, never on a command line. Never printed."""
	if not t.get("staging"):
		die(f"{t['id']} is not a staging tenant: the check account exists on staging tenants only, and checks never open a customer tenant's desk")
	site = t["site_name"]
	path = (checks_dir or STACK / "secrets/checks") / f"{site}.check"
	new = rotate or not path.exists()
	password = secrets.token_urlsafe(36) if new else path.read_text().strip()
	cmd = [str(REPO / "ops/stack.sh"), "exec", "-T", "backend", "bench", "--site", site, "execute", "estate_ops.check_account.set_password"]
	out = (runner or subprocess.run)(cmd, input=password, capture_output=True, text=True)
	if out.returncode != 0:
		die(f"the site refused the check account:\n{(out.stderr or out.stdout).strip()[-600:]}")
	if new:
		write_secret(path, password)
	print(json.dumps({"tenant": t["id"], "site": site, "check_account": "rotated" if rotate else "installed" if new else "confirmed"}))


def page_links(t, out_path, seed: bool, runner=None):
	"""Real guest links (a pay link, a notice link, a rent registration link, a rent review link, a renewal offer link, a quit notice link, an exit certificate link) for ops/clickthrough.sh to open, written to <out_path> as JSON: a file for the browser's
	container, never printed. Staging tenants only (the site refuses anything else too). Tokens expire within two days. With --seed the demo records the links need are made."""
	if not t.get("staging"):
		die(f"{t['id']} is not a staging tenant: check links are made on staging tenants only")
	out = (runner or bench_execute)(t["site_name"], "estate_ops.demo_seed.page_links", {"seed": 1 if seed else 0})
	line = [x for x in out.splitlines() if x.startswith("{")]
	data = json.loads(line[-1]) if line else die(f"the site made no links:\n{out.strip()[-400:]}")
	pathlib.Path(out_path).write_text(json.dumps(data))
	print(json.dumps({"tenant": t["id"], "links": sorted(data["links"]), "missing": data["missing"]}))


def lan_url(t: dict, url: str) -> str:
	"""The same path on http://<site>:8042, for staging reached through a hosts file."""
	from urllib.parse import urlsplit

	parts = urlsplit(url)
	return f"http://{t['site_name']}:8042{parts.path}" + (f"?{parts.query}" if parts.query else "")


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
	# who ran it: the host user (inside the container the user is only "frappe"), recorded as `by` on every change that keeps one
	return stack("exec", "-T", "-e", f"ESTAVO_OPERATOR={getpass.getuser()}", "hooks", "/home/frappe/frappe-bench/env/bin/python", "-c",
	             "import sys; sys.path.insert(0, '/home/frappe/frappe-bench/apps/estate_ops/services/hooks'); "
	             "from estavo_hooks.cli import main; main(sys.argv[1:])", *args)


# -- Paystack test and live (spec 6, phase 3b) ---------------------------------------------------------------------
KEY_PREFIXES = {"test": ("sk_test_", "rk_test_"), "live": ("sk_live_", "rk_live_")}
HOOKS_SECRETS = STACK / "secrets/hooks"


def key_kind(key: str) -> str:
	return next((env for env, prefixes in KEY_PREFIXES.items() if key.startswith(prefixes)), "unknown")


def _parse_key_file(text: str) -> str:
	sys.path.insert(0, str(REPO / "services/hooks"))
	from estavo_hooks.config import parse_key_file  # the same reader estavo-hooks uses
	return parse_key_file(text)


def paystack_key(env: str, read=getpass.getpass, secrets_dir: pathlib.Path | None = None) -> dict:
	"""Store the key of one environment. It is asked without echo, checked by its prefix (sk_live_ is never a test key, and
	sk_test_ never a live key), written with mode 600 and never printed. estavo-hooks reads it on its next call."""
	secrets_dir = secrets_dir or HOOKS_SECRETS
	key = read(f"Paystack {env} secret key (not shown): ").strip()
	kind = key_kind(key)
	if kind != env:
		die(f"refused: that is {'a ' + kind if kind != 'unknown' else 'not a Paystack secret'} key, and this is the {env} key")
	write_secret(secrets_dir / f"paystack-{env}.env", f"PAYSTACK_SECRET_KEY={key}\n")
	return {"environment": env, "key": "stored"}


def paystack_key_migrate(secrets_dir: pathlib.Path | None = None) -> dict:
	"""Phase 3's single file becomes paystack-test.env, once, and only if it holds a test key. Prints nothing of the key."""
	secrets_dir = secrets_dir or HOOKS_SECRETS
	old, new = secrets_dir / "paystack_secret_key", secrets_dir / "paystack-test.env"
	if not old.exists():
		return {"migrated": False, "why": "no phase 3 key file (nothing to move)"}
	if new.exists():
		return {"migrated": False, "why": "paystack-test.env already exists; the phase 3 file is left as it is"}
	key = _parse_key_file(old.read_text())
	if key_kind(key) != "test":
		die("refused: the phase 3 key file does not hold a test key; store keys with paystack-key test|live")
	write_secret(new, f"PAYSTACK_SECRET_KEY={key}\n")
	old.unlink()
	return {"migrated": True, "file": "paystack-test.env"}


def set_environment_text(text: str, env: str, entry: dict) -> str:
	"""The registry entry with payments.environment set and a line appended to payments.environment_log (kept forever)."""
	import yaml

	data = yaml.safe_load(text) or {}
	pay = data.setdefault("payments", {})
	pay["environment"] = env
	pay.setdefault("environment_log", []).append(entry)
	head = [line for line in text.splitlines() if line.startswith("#")]
	body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False)
	return ("\n".join(head) + "\n" if head else "") + body


def paystack_environment(t: dict, env: str, confirm: bool, requested_by: str, now=None, log_site=True) -> dict:
	"""ESTAVO Master switches a tenant between Paystack test and live (spec 6, phase 3b): --confirm and --requested-by are
	required, a staging tenant is never live, and live needs the live key installed in estavo-hooks. Logged in the registry,
	in master-actions.jsonl and in the site's Master Action Log. Commit ops/tenants/ afterwards."""
	if env not in ("test", "live"):
		die("the environment is test or live")
	if not confirm or len((requested_by or "").strip()) < 2:
		die('switching a tenant\'s Paystack environment needs --confirm and --requested-by "<who asked>"')
	current = (t.get("payments") or {}).get("environment", "test")
	if current == env:
		return {"tenant": t["id"], "environment": env, "changed": False}
	if env == "live":
		if t.get("staging"):
			die(f"{t['id']} is a staging tenant: staging tenants are never live")
		if (t.get("payments") or {}).get("allow_no_subaccount"):
			die(f"{t['id']} has payments.allow_no_subaccount set: remove it before going live")
		live = HOOKS_SECRETS / "paystack-live.env"
		if not live.exists() or key_kind(_parse_key_file(live.read_text())) != "live":
			die("no live key is installed in estavo-hooks (ops/tenant.py paystack-key live)")
	entry = {"at": (now or dt.datetime.now(dt.UTC)).isoformat(timespec="seconds"), "from": current, "to": env,
	         "by": getpass.getuser(), "requested_by": requested_by.strip()}
	path = REPO / "ops/tenants" / f"{t['id']}.yaml"
	new_text = set_environment_text(path.read_text(), env, entry)
	import yaml

	problems = registry._check_one(yaml.safe_load(new_text), path.stem)
	if problems:
		die("the registry would be invalid: " + "; ".join(problems))
	path.write_text(new_text)
	with open(STACK / "master-actions.jsonl", "a") as f:
		f.write(json.dumps({"action": "paystack-environment", "tenant": t["id"], **entry}) + "\n")
	if log_site:
		bench_execute(t["site_name"], "estate_ops.master.log_action",
		              {"action": f"Paystack environment: {current} to {env}", "target": t["id"],
		               "reason": f"requested by {requested_by.strip()}", "details": json.dumps(entry)})
	print("commit ops/tenants/ and run ops/stack.sh sync; estavo-hooks re-reads the registry within 30 s", file=sys.stderr)
	return {"tenant": t["id"], "environment": env, "changed": True}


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
		p.add_argument("--reset-link", action="store_true", help="send no e-mail; print a one-time password-reset link instead")
		p.add_argument("--lan", action="store_true", help="with --reset-link: the link on http://<site>:8042 (staging via a hosts file)")
	rl = sub.add_parser("reset-link")
	rl.add_argument("tenant")
	rl.add_argument("--email", required=True)
	rl.add_argument("--lan", action="store_true", help="the link on http://<site>:8042 (staging via a hosts file)")
	h = sub.add_parser("hooks-credential")
	h.add_argument("tenant")
	h.add_argument("--rotate", action="store_true")
	nc = sub.add_parser("new-client", help="write a new client's registry file (and provision it)")
	nc.add_argument("id")
	nc.add_argument("--name", required=True, help="the company's name")
	nc.add_argument("--code", required=True, help="3-4 capital letters: the payment reference prefix")
	nc.add_argument("--type", dest="tenant_type", choices=["estate", "rental"], required=True)
	nc.add_argument("--site", required=True, help="the client's site name, e.g. client.flexsourceltd.com")
	nc.add_argument("--requested-by", default="")
	nc.add_argument("--provision", action="store_true", help="then run ops/provision_tenant.sh (makes the site: several minutes)")
	nco = sub.add_parser("netavo-connect", help="Flexsource: connect a client's site to NETAVO (the secret is read from a file, never printed)")
	nco.add_argument("tenant")
	nco.add_argument("--base-url", required=True)
	nco.add_argument("--client-id", required=True)
	nco.add_argument("--secret-file", required=True)
	nco.add_argument("--mode", choices=["sandbox", "live"], default="sandbox")
	nco.add_argument("--scopes", default="services:read services:control")
	nwh = sub.add_parser("netavo-webhook", help="Flexsource: set a client's NETAVO webhook for estavo-hooks (the signing secret is read from a file, never printed)")
	nwh.add_argument("tenant")
	nwh.add_argument("--connection-id", required=True, help="the subscription id NETAVO gave (it is in the webhook URL)")
	nwh.add_argument("--secret-file", default="")
	nwh.add_argument("--end-overlap", action="store_true", help="a secret rotation is over: stop accepting the previous secret")
	npz = sub.add_parser("netavo-pause", help="the Master's kill switch for a client's NETAVO holds: no new holds, releases still go through")
	npz.add_argument("tenant")
	npz.add_argument("state", choices=["on", "off"])
	ts = sub.add_parser("training-site", help="make the client's practice site for staff training")
	ts.add_argument("tenant")
	tr_ = sub.add_parser("training-reset", help="restore a practice site's reference copy")
	tr_.add_argument("tenant", nargs="?")
	tr_.add_argument("--all", action="store_true")
	trm = sub.add_parser("training-remove", help="drop a practice site")
	trm.add_argument("tenant")
	trm.add_argument("--confirm", default="", help="the practice site's full site name")
	ca = sub.add_parser("check-account")
	ca.add_argument("tenant")
	ca.add_argument("--rotate", action="store_true")
	pl = sub.add_parser("page-links")
	pl.add_argument("tenant")
	pl.add_argument("--out", required=True)
	pl.add_argument("--seed", action="store_true", help="make the demo records the links need (a demo estate only)")
	ps = sub.add_parser("paystack-subaccount")
	ps.add_argument("action", choices=["create", "refresh", "status", "set", "disable", "enable", "history"])
	ps.add_argument("tenant")
	ps.add_argument("--business-name")
	ps.add_argument("--bank-code")
	ps.add_argument("--account-number")
	ps.add_argument("--code")
	ps.add_argument("--verified", action="store_true")
	ps.add_argument("--confirm-name")
	ps.add_argument("--reason", default="")
	wl = sub.add_parser("wallet")
	wl.add_argument("tenant")
	for name in ("wallet-credit", "wallet-debit"):
		w = sub.add_parser(name)
		w.add_argument("tenant")
		w.add_argument("--category", required=True)
		w.add_argument("--amount", required=True, help="naira")
		w.add_argument("--reason", required=True)
		w.add_argument("--reference", default="")
	rc = sub.add_parser("paystack-reconcile")
	rc.add_argument("tenant")
	rc.add_argument("--since", required=True)
	rc.add_argument("--until", default="")
	rc.add_argument("--apply", action="store_true", help="re-apply what is missing (without it, only list)")
	mt = sub.add_parser("maintenance")
	mt.add_argument("tenant")
	mt.add_argument("state", choices=["on", "off"])
	tf = sub.add_parser("staff-2fa")
	tf.add_argument("tenant")
	tf.add_argument("state", choices=["on", "off"])
	tr = sub.add_parser("staff-2fa-reset")
	tr.add_argument("tenant")
	tr.add_argument("--email", required=True)
	tr.add_argument("--reason", required=True, help="who asked and how they were identified (A11)")
	pa = sub.add_parser("payment-alerts")
	pa.add_argument("--ack", type=int)
	pa.add_argument("--note", default="")
	sub.add_parser("lock-prefixes")
	psl = sub.add_parser("platform-settings")
	psl.add_argument("--plain", action="store_true", help="a table instead of JSON")
	pst = sub.add_parser("platform-setting")
	pst.add_argument("key")
	pst.add_argument("value")
	pst.add_argument("--effective")
	pst.add_argument("--reason", default="")
	pst.add_argument("--by", help="who is recorded as having made the change (default: you; the console's runner passes the operator)")
	ipd = sub.add_parser("invoice-paid")
	ipd.add_argument("number")
	ipd.add_argument("--reference", required=True)
	wau = sub.add_parser("wa-usage")
	wau.add_argument("tenant")
	wau.add_argument("period", help="YYYY-MM")
	stm = sub.add_parser("statements")
	stm.add_argument("tenant", nargs="?")
	plg = sub.add_parser("platform-ledger")
	plg.add_argument("period")
	pk = sub.add_parser("paystack-key")
	pk.add_argument("which", choices=["test", "live", "migrate"])
	pe = sub.add_parser("paystack-environment")
	pe.add_argument("tenant")
	pe.add_argument("environment", choices=["test", "live"])
	pe.add_argument("--confirm", action="store_true")
	pe.add_argument("--requested-by", default="")
	w = sub.add_parser("whatsapp")
	w.add_argument("tenant")
	w.add_argument("--token-file")
	w.add_argument("--rotate-verify", action="store_true")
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
	if args.cmd == "paystack-key":
		print(json.dumps(paystack_key_migrate() if args.which == "migrate" else paystack_key(args.which)))
		return None
	if args.cmd in ("platform-settings", "statements", "platform-ledger"):
		print(hooks_cli(args.cmd, *([args.tenant] if args.cmd == "statements" and args.tenant else []), *([args.period] if args.cmd == "platform-ledger" else []),
		                *(["--plain"] if args.cmd == "platform-settings" and args.plain else [])).strip())
		return None
	if args.cmd in ("wallet", "wallet-credit", "wallet-debit"):
		extra = ["--category", args.category, "--amount", args.amount, "--reason", args.reason, "--reference", args.reference,
		         "--by", getpass.getuser()] if args.cmd != "wallet" else []
		print(hooks_cli(args.cmd, args.tenant, *extra).strip())
		return None
	if args.cmd == "invoice-paid":
		print(hooks_cli("invoice-paid", args.number, "--reference", args.reference, "--by", getpass.getuser()).strip())
		return None
	if args.cmd == "wa-usage":
		print(hooks_cli("wa-usage", args.tenant, args.period).strip())
		return None
	if args.cmd == "platform-setting":
		print(hooks_cli("platform-setting", args.key, args.value, "--reason", args.reason, "--by", args.by or getpass.getuser(), *(["--effective", args.effective] if args.effective else [])).strip())
		return None
	if args.cmd == "paystack-reconcile":
		print(hooks_cli("paystack-reconcile", args.tenant, "--since", args.since, *(["--until", args.until] if args.until else []),
		                *(["--apply"] if args.apply else [])).strip())
		return None
	if args.cmd == "payment-alerts":
		extra = ["--ack", str(args.ack), "--note", args.note] if args.ack is not None else []
		print(hooks_cli("alerts", *extra).strip())
		return None
	if args.cmd == "new-client":
		return print(json.dumps(new_client(args.id, args.name, args.code, args.tenant_type, args.site, args.requested_by, args.provision)))
	if args.cmd == "training-reset" and (args.all or not args.tenant):
		import training

		results = training.training_reset_all()
		print(json.dumps(results))
		return 1 if any(not r.get("reset") for r in results) else None
	tenants = registry.load()
	if args.cmd == "lock-prefixes":
		return lock_prefixes(tenants)
	if args.tenant not in tenants:
		die(f"unknown tenant {args.tenant!r}")
	t = tenants[args.tenant]
	if args.cmd in ("training-site", "training-reset", "training-remove"):
		import training

		if args.cmd == "training-site":
			print(json.dumps(training.training_site(t)))
		elif args.cmd == "training-reset":
			print(json.dumps(training.training_reset(t["id"])))
		else:
			print(json.dumps(training.training_remove(t, args.confirm)))
		return None
	if args.cmd == "maintenance":
		import restore

		return restore.maintenance(t["id"], args.state)
	if args.cmd == "staff-2fa-reset":
		out = bench_execute(t["site_name"], "estate_ops.staff_2fa.reset", {"email": args.email, "reason": args.reason, "by": getpass.getuser()})
		line = [x for x in out.splitlines() if x.startswith("{")]
		print(line[-1] if line else "done")
		return None
	if args.cmd == "staff-2fa":
		stack("exec", "-T", "backend", "bench", "--site", t["site_name"], "set-config", "estavo_staff_2fa", "1" if args.state == "on" else "0", "-p")
		bench_execute(t["site_name"], "estate_ops.staff_2fa.apply", {})
		print(f"{t['id']}: staff two-factor {args.state} (Estate President, Estate Administrator, Finance Office; authenticator app)")
		return None
	if args.cmd == "hooks-credential":
		return hooks_credential(t, args.rotate)
	if args.cmd == "netavo-connect":
		return netavo_connect(t, args.base_url, args.client_id, args.secret_file, args.mode, args.scopes)
	if args.cmd == "netavo-webhook":
		if not args.end_overlap and not args.secret_file:
			die("--secret-file is needed (or --end-overlap)")
		return netavo_webhook(t, args.connection_id, args.secret_file, args.end_overlap)
	if args.cmd == "netavo-pause":
		stack("exec", "-T", "backend", "bench", "--site", t["site_name"], "set-config", "netavo_paused", "1" if args.state == "on" else "0", "-p")
		print(f"{t['id']}: NETAVO holds {'paused (no new holds; releases still go through)' if args.state == 'on' else 'resumed'}")
		return None
	if args.cmd == "check-account":
		return check_account(t, args.rotate)
	if args.cmd == "page-links":
		return page_links(t, args.out, args.seed)
	if args.cmd == "reset-link":
		out = bench_execute(t["site_name"], "estate_ops.onboarding_people.reset_link_json", {"email": args.email})
		line = [x for x in out.splitlines() if x.startswith("{")]
		data = json.loads(line[-1]) if line else die(out.strip())
		print(json.dumps(dict(data, reset_link=lan_url(t, data["reset_link"]) if args.lan else data["reset_link"])))
		return None
	if args.cmd == "paystack-environment":
		print(json.dumps(paystack_environment(t, args.environment, args.confirm, args.requested_by)))
		return None
	if args.cmd == "whatsapp":
		return whatsapp_credentials(t, args.token_file, args.rotate_verify)
	if args.cmd == "paystack-subaccount":
		if args.action == "create":
			if not (args.business_name and args.bank_code and args.account_number):
				die("create needs --business-name, --bank-code and --account-number")
			print(hooks_cli("subaccount-create", t["id"], "--business-name", args.business_name, "--bank-code", args.bank_code,
			                "--account-number", args.account_number, *(["--confirm-name", args.confirm_name] if args.confirm_name else [])).strip())
		elif args.action == "set":
			if not args.code:
				die("set needs --code")
			print(hooks_cli("subaccount-set", t["id"], "--code", args.code, "--reason", args.reason, *(["--verified"] if args.verified else [])).strip())
		elif args.action in ("disable", "enable"):
			print(hooks_cli("subaccount-" + args.action, t["id"], "--reason", args.reason).strip())
		elif args.action == "history":
			print(hooks_cli("history", t["id"]).strip())
		elif args.action == "refresh":
			print(hooks_cli("subaccount-refresh", t["id"]).strip())
		else:
			print(json.dumps(json.loads(hooks_cli("status"))["tenants"].get(t["id"], {}), indent=1))
		return None
	out = bench_execute(t["site_name"], "estate_ops.onboarding_people.create_json",
	                    {"role": ROLE[args.cmd], "email": args.email, "full_name": args.name, "company": t["company"]["name"],
	                     "additional": int(args.additional), "reset_link": int(args.reset_link)})
	line = [x for x in out.splitlines() if x.startswith("{")]
	if line and args.reset_link and args.lan:
		data = json.loads(line[-1])
		if data.get("reset_link"):
			data["reset_link"] = lan_url(t, data["reset_link"])
		print(json.dumps(data))
		return
	print(line[-1] if line else out.strip())


if __name__ == "__main__":
	main()
