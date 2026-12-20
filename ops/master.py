#!/usr/bin/env python3
"""ESTAVO Master on the ops host (spec section 10), until the Master console exists.

    ops/master.py keygen [--kid master-2026-1]
    ops/master.py open <tenant> --reason "..." [--as <user>] [--lan | --admin]
    ops/master.py link --all --reason "..." [--lan | --admin]   one link per active tenant on this bench, in one go
    (once ops/stack.sh admin-enforce is on, links always point at https://<tenant-id>.admin.flexsource.internal:<port>)

`open` mints a one-time link (Ed25519 with the Master key, audience = the tenant's site, valid 60 s, a nonce used once)
that opens the tenant's desk as its Master user, impersonating `--as` if given. Frappe's in-app alert and "Security
Alert" e-mail tell the impersonated user, with the reason. Every link is logged centrally in
~/estavo-stack/master-actions.jsonl (and on the site, in its Master Action Log, when used).

The private key lives in ~/.config/estavo/master/<kid>.key (mode 600), separate from the licence key, never printed,
never in git or an image. Its public half goes in estate_ops/master_keys.py."""
import argparse
import base64
import datetime as dt
import getpass
import json
import os
import pathlib
import secrets
import sys
import time

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "ops"))
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import registry  # noqa: E402
from estate_ops.licensing import core  # noqa: E402

KEY_DIR = pathlib.Path(os.environ.get("ESTAVO_MASTER_KEYS", pathlib.Path.home() / ".config/estavo/master"))
STACK = pathlib.Path(os.environ.get("ESTAVO_STACK", pathlib.Path.home() / "estavo-stack"))
LIFETIME = 60
BASES = {"public": "https://{site}", "lan": "http://{site}:8042"}  # lan: staging through a hosts file, straight to the stack
ADMIN_DOMAIN = "admin.flexsource.internal"


def die(msg, code=1):
	print(msg, file=sys.stderr)
	sys.exit(code)


def keygen(kid):
	KEY_DIR.mkdir(parents=True, exist_ok=True)
	os.chmod(KEY_DIR, 0o700)
	path = KEY_DIR / f"{kid}.key"
	if path.exists():
		die(f"REFUSED: {path} exists (a key is never overwritten)")
	key = Ed25519PrivateKey.generate()
	pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
	fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
	with os.fdopen(fd, "wb") as f:
		f.write(pem)
	print(f"created {path} (mode 600). Back it up offline; it is never printed.")
	print(f"public key, to add to estate_ops/master_keys.py:\n    {kid!r}: {core.public_key_b64(key)!r},")


def load_key():
	keys = sorted(KEY_DIR.glob("*.key")) if KEY_DIR.exists() else []
	if len(keys) != 1:
		die(f"need exactly one Master key in {KEY_DIR} (found {len(keys)}): ops/master.py keygen")
	if keys[0].stat().st_mode & 0o077:
		die(f"REFUSED: {keys[0]} is readable by others; chmod 600 it")
	return keys[0].stem, serialization.load_pem_private_key(keys[0].read_bytes(), password=None)


def mint(site: str, reason: str, as_user: str | None, kid: str, key, now: float | None = None) -> tuple:
	now = int(time.time() if now is None else now)
	payload = {"v": 1, "kid": kid, "aud": site, "iat": now, "exp": now + LIFETIME, "nonce": secrets.token_urlsafe(18),
	           "as": as_user or "", "reason": reason.strip()}
	sig = base64.b64encode(key.sign(core.canonical(payload))).decode()
	token = base64.urlsafe_b64encode(json.dumps({"payload": payload, "sig": sig}, separators=(",", ":")).encode()).decode().rstrip("=")
	return payload, token


def stack_env(name: str, default: str = "") -> str:
	"""A setting of the stack's .env (no secrets in it)."""
	try:
		for line in (STACK / ".env").read_text().splitlines():
			if line.startswith(name + "="):
				return line.split("=", 1)[1].strip() or default
	except OSError:
		pass
	return default


def admin_enforced() -> bool:
	return stack_env("ESTAVO_ADMIN_ENFORCE") == "1"


def base_url(t: dict, base: str | None) -> str:
	"""Where a link opens. With the channel rules on (ops/stack.sh admin-enforce on) a Master link works only on the admin channel,
	so that is where it points, whatever else was asked; before that, as it always did."""
	if admin_enforced() or base == "admin":
		return f"https://{t['id']}.{ADMIN_DOMAIN}:{stack_env('ESTAVO_ADMIN_PORT', '8044')}"
	return BASES[base or "public"].format(site=t["site_name"])


def issue(t: dict, reason: str, as_user: str | None, kid: str, key, base: str | None = None) -> str:
	"""One link for one tenant, logged in master-actions.jsonl before it is shown."""
	payload, token = mint(t["site_name"], reason, as_user, kid, key)
	url = base_url(t, base) + f"/api/method/estate_ops.master.enter?token={token}"
	entry = {"at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "by": getpass.getuser(), "tenant": t["id"],
	         "site": t["site_name"], "as": payload["as"], "reason": payload["reason"], "nonce": payload["nonce"]}
	with open(STACK / "master-actions.jsonl", "a") as f:
		f.write(json.dumps(entry) + "\n")
	return url


def _reason(args):
	if len((args.reason or "").strip()) < 3:
		die("a reason is required (it is shown to an impersonated user and kept in the logs)")
	return args.reason


def open_link(args):
	tenants = registry.load()
	if args.tenant not in tenants:
		die(f"unknown tenant {args.tenant!r}")
	reason = _reason(args)
	kid, key = load_key()
	print(issue(tenants[args.tenant], reason, args.as_user, kid, key, "admin" if args.admin else "lan" if args.lan else None))
	print(f"valid {LIFETIME} s, once. Logged in {STACK / 'master-actions.jsonl'}.", file=sys.stderr)


def active_tenants(tenants: dict, bench: str) -> list:
	return [t for t in tenants.values() if t.get("bench") == bench and t.get("status", "active") == "active"]


def link_all(args):
	"""A link for every active tenant on this bench: each one separate (its own audience and nonce), each logged."""
	reason = _reason(args)
	tenants = active_tenants(registry.load(), args.bench)
	if not tenants:
		die(f"no active tenants on bench {args.bench}")
	kid, key = load_key()
	for t in tenants:
		print(f"{t['id']:<16} {issue(t, reason, None, kid, key, 'admin' if args.admin else 'lan' if args.lan else None)}")
	print(f"{len(tenants)} link(s), each valid {LIFETIME} s and once. Logged in {STACK / 'master-actions.jsonl'}.", file=sys.stderr)


def main(argv=None):
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	sub = ap.add_subparsers(dest="cmd", required=True)
	k = sub.add_parser("keygen")
	k.add_argument("--kid", default=f"master-{dt.date.today():%Y}-1")
	o = sub.add_parser("open")
	o.add_argument("tenant")
	o.add_argument("--reason", required=True)
	o.add_argument("--as", dest="as_user")
	o.add_argument("--lan", action="store_true", help="http://<site>:8042 (staging through a hosts file)")
	o.add_argument("--admin", action="store_true", help="the admin channel's URL (the default once ops/stack.sh admin-enforce is on)")
	ln = sub.add_parser("link")
	ln.add_argument("--all", action="store_true", required=True, help="every active tenant on this bench")
	ln.add_argument("--reason", required=True)
	ln.add_argument("--bench", default=os.environ.get("ESTAVO_BENCH", "billing-main"))
	ln.add_argument("--lan", action="store_true", help="http://<site>:8042 (staging through a hosts file)")
	ln.add_argument("--admin", action="store_true", help="the admin channel's URL (the default once ops/stack.sh admin-enforce is on)")
	args = ap.parse_args(argv)
	{"keygen": lambda: keygen(args.kid), "open": lambda: open_link(args), "link": lambda: link_all(args)}[args.cmd]()


if __name__ == "__main__":
	main()
