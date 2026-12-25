#!/usr/bin/env python3
"""The Master console site and the operators' single sign-on, on the ops host (spec 4.2 and 4.4).

    ops/console.py create                         make the console site (once) and register every tenant's sign-in client
    ops/console.py register-client <tenant>|--all [--if-console]    a tenant's OAuth client on the console + its secret file
    ops/console.py operator-add <email> --name "Full Name"          an operator account (role "Flexsource Operations Master", 2FA)
    ops/console.py operator-2fa <email>           the authenticator-app setup URI: prints a secret, run it in your own shell
    ops/console.py operator-reset-link <email>    a one-time password-reset link: prints a credential, run it in your own shell
    ops/console.py operator-remove <email> --reason R               disable the account AND end their sessions on every tenant
    ops/console.py revoke <email> --reason R      end an operator's open sessions on every tenant site
    ops/console.py hooks-credential [--rotate]   the console's own credential for estavo-hooks' read-only views (never printed)
    ops/console.py status

The console is reachable only on the admin channel (docs/admin-channel.md). Nothing here ever prints a client secret."""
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

BENCH = os.environ.get("ESTAVO_BENCH", "billing-main")
ADMIN_DOMAIN = registry.ADMIN_DOMAIN
CALLBACK = "/api/method/estate_ops.sso.callback"
SECRET_MOUNT = "/run/estavo-secrets"  # where the backend sees secrets/sites


def die(msg, code=1):
	print(msg, file=sys.stderr)
	sys.exit(code)


def env_value(name: str, default: str = "") -> str:
	try:
		for line in (STACK / ".env").read_text().splitlines():
			if line.startswith(name + "="):
				return line.split("=", 1)[1].strip() or default
	except OSError:
		pass
	return default


def console_site() -> str | None:
	return (registry.load_platform().get("console") or {}).get("site_name")


def stack(*args, check=True) -> str:
	out = subprocess.run([str(REPO / "ops/stack.sh"), *args], capture_output=True, text=True)
	if check and out.returncode != 0:
		die(f"ops/stack.sh {args[0]} failed:\n{((out.stderr or '') + (out.stdout or '')).strip()[-800:]}")
	return out.stdout or ""


def bench(site: str, method: str, kwargs: dict | None = None) -> str:
	"""A function of the app on one site, through bench in the backend container."""
	cmd = ["exec", "-T", "backend", "bench", "--site", site, "execute", method]
	if kwargs is not None:
		cmd += ["--kwargs", json.dumps(kwargs)]
	return stack(*cmd)


def last_line(out: str) -> str:
	lines = [l for l in out.strip().splitlines() if l.strip()]
	return lines[-1] if lines else ""


def redirect_uri(tenant_id: str, port: str | None = None) -> str:
	return f"https://{tenant_id}.{ADMIN_DOMAIN}:{port or env_value('ESTAVO_ADMIN_PORT', '8044')}{CALLBACK}"


def new_client_secret(path: pathlib.Path) -> bool:
	"""A random 64-character secret, mode 600, made once and never shown. True if it was created now."""
	if path.exists() and path.stat().st_size >= 32:
		return False
	path.parent.mkdir(parents=True, exist_ok=True)
	fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
	with os.fdopen(fd, "w") as f:
		f.write(secrets.token_hex(32))
	return True


def active_tenants(tenants: dict) -> list:
	return [t for t in tenants.values() if t["bench"] == BENCH and t.get("status", "active") == "active"]


def register_client(t: dict, console: str) -> dict:
	"""The tenant's OAuth client on the console (named after its site), its secret file for the tenant's own client, and the flag
	that turns the sign-in on for that site."""
	secret_file = STACK / "secrets/sites" / f"{t['site_name']}.sso-secret"
	made = new_client_secret(secret_file)
	out = bench(console, "estate_ops.sso.register_client",
	            {"site_name": t["site_name"], "secret_file": f"{SECRET_MOUNT}/{t['site_name']}.sso-secret", "redirect_uris": [redirect_uri(t["id"])]})
	stack("exec", "-T", "backend", "bench", "--site", t["site_name"], "set-config", "estavo_sso_enabled", "1", "-p")
	return {"tenant": t["id"], "client_id": t["site_name"], "secret": "created" if made else "kept", "registered": bool(out)}


def common_config(console: str):
	"""Where the tenants' clients find the console: the browser's URL (admin channel) and the internal one (server to server)."""
	port = env_value("ESTAVO_ADMIN_PORT", "8044")
	stack("exec", "-T", "backend", "bench", "set-config", "-g", "estavo_console_url", f"https://{console}:{port}")
	stack("exec", "-T", "backend", "bench", "set-config", "-gp", "estavo_console_internal", json.dumps({"url": "http://backend:8000", "site": console}))


def create(args):
	console = console_site() or die("no console.site_name in ops/platform.yaml")
	tenants = registry.load()
	exists = "yes" in stack("exec", "-T", "backend", "bash", "-c", f"test -f sites/{console}/site_config.json && echo yes", check=False)
	if not exists:
		pw = STACK / "secrets/sites" / f"{console}.admin"
		new_client_secret(pw)  # the console's own Administrator password: a file, never shown (the same helper makes a random one)
		stack("exec", "-T", "backend", "bash", "-c",
		      f'set -e; bench new-site "{console}" --mariadb-user-host-login-scope=% --db-root-username root '
		      f'--db-root-password "$(cat /run/secrets/db_root_password)" --admin-password "$(cat {SECRET_MOUNT}/{console}.admin)" '
		      f'--install-app erpnext --install-app estate_ops')
	stack("exec", "-T", "backend", "bench", "--site", console, "set-config", "estavo_console", "1", "-p")
	stack("exec", "-T", "backend", "bench", "--site", console, "set-config", "host_name", f"https://{console}:{env_value('ESTAVO_ADMIN_PORT', '8044')}")
	common_config(console)
	print(last_line(bench(console, "estate_ops.sso.setup_console")))
	hooks_credential(console=console)
	stack("reload-map", check=False)
	for t in active_tenants(tenants):
		print(json.dumps(register_client(t, console)))
	print(f"the console is {console}; add an operator with: ops/console.py operator-add <email> --name \"...\"")


def hooks_credential(args=None, console: str | None = None):
	"""The console's own credential for estavo-hooks' read-only views: one random token, kept in secrets/hooks/sites/<console>.token (what
	hooks reads) and secrets/sites/<console>.hooks-token (what the backend mounts), then copied into the console's site_config. Never
	printed. A tenant's credential cannot read those views, and this one cannot use a tenant's endpoints."""
	console = console or need_console()
	hooks_file = STACK / "secrets/hooks/sites" / f"{console}.token"
	site_file = STACK / "secrets/sites" / f"{console}.hooks-token"
	rotate = bool(getattr(args, "rotate", False))
	if rotate and hooks_file.exists():
		hooks_file.unlink()
	created = new_client_secret(hooks_file)
	site_file.parent.mkdir(parents=True, exist_ok=True)
	token = hooks_file.read_text().strip()
	fd = os.open(site_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)  # the backend reads it as uid 1000 through the read-only mount
	with os.fdopen(fd, "w") as f:
		f.write(token)
	print(last_line(bench(console, "estate_ops.payments.hooks_client.install_token")))
	print(json.dumps({"console": console, "credential": "rotated" if rotate else ("created" if created else "installed")}))


def need_console() -> str:
	return console_site() or die("no console.site_name in ops/platform.yaml")


def operator_add(args):
	print(last_line(bench(need_console(), "estate_ops.sso.add_operator", {"email": args.email, "full_name": args.name})))


def operator_2fa(args):
	# a secret: the URI goes to this terminal only, for the person who runs it
	print(last_line(bench(need_console(), "estate_ops.sso.operator_otp_uri", {"email": args.email})).strip("'\""))


def operator_reset_link(args):
	print(last_line(bench(need_console(), "estate_ops.sso.operator_reset_link", {"email": args.email})).strip("'\""))


def revoke_everywhere(email: str, reason: str) -> list:
	out = []
	for t in active_tenants(registry.load()):
		out.append({t["id"]: last_line(bench(t["site_name"], "estate_ops.sso.revoke_operator", {"email": email, "reason": reason}))})
	return out


def revoke(args):
	if len((args.reason or "").strip()) < 3:
		die("a reason is required")
	print(json.dumps(revoke_everywhere(args.email, args.reason)))


def operator_remove(args):
	if len((args.reason or "").strip()) < 3:
		die("a reason is required")
	print(last_line(bench(need_console(), "estate_ops.sso.remove_operator", {"email": args.email})))
	print(json.dumps(revoke_everywhere(args.email, args.reason)))


def register(args):
	console = console_site()
	if not console:
		if args.if_console:
			print("no console site configured: single sign-on is not set up for this tenant yet")
			return
		die("no console.site_name in ops/platform.yaml")
	exists = "yes" in stack("exec", "-T", "backend", "bash", "-c", f"test -f sites/{console}/site_config.json && echo yes", check=False)
	if not exists:
		if args.if_console:
			print("the console site does not exist yet (ops/console.py create): single sign-on is not set up for this tenant yet")
			return
		die("the console site does not exist: ops/console.py create")
	tenants = registry.load()
	chosen = active_tenants(tenants) if args.all else [tenants[args.tenant]] if args.tenant in tenants else die(f"unknown tenant {args.tenant!r}")
	for t in chosen:
		print(json.dumps(register_client(t, console)))


def status(args):
	console = console_site()
	exists = bool(console) and "yes" in stack("exec", "-T", "backend", "bash", "-c", f"test -f sites/{console}/site_config.json && echo yes", check=False)
	print(json.dumps({"console_site": console, "exists": exists, "admin_url": f"https://{console}:{env_value('ESTAVO_ADMIN_PORT', '8044')}" if console else None}))


def main(argv=None):
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	sub = ap.add_subparsers(dest="cmd", required=True)
	sub.add_parser("create")
	r = sub.add_parser("register-client")
	r.add_argument("tenant", nargs="?")
	r.add_argument("--all", action="store_true")
	r.add_argument("--if-console", action="store_true", help="do nothing (and succeed) when there is no console site yet")
	a = sub.add_parser("operator-add")
	a.add_argument("email")
	a.add_argument("--name", required=True)
	for name in ("operator-2fa", "operator-reset-link"):
		sub.add_parser(name).add_argument("email")
	for name in ("operator-remove", "revoke"):
		p = sub.add_parser(name)
		p.add_argument("email")
		p.add_argument("--reason", required=True)
	sub.add_parser("hooks-credential").add_argument("--rotate", action="store_true")
	sub.add_parser("status")
	args = ap.parse_args(argv)
	if args.cmd == "register-client" and not (args.tenant or args.all):
		die("register-client needs a tenant or --all")
	{"create": create, "register-client": register, "operator-add": operator_add, "operator-2fa": operator_2fa,
	 "operator-reset-link": operator_reset_link, "operator-remove": operator_remove, "revoke": revoke, "hooks-credential": hooks_credential, "status": status}[args.cmd](args)


if __name__ == "__main__":
	main()
