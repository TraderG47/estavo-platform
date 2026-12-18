#!/usr/bin/env python3
"""ESTAVO Master on the ops host (spec section 10), until the Master console exists.

    ops/master.py keygen [--kid master-2026-1]
    ops/master.py open <tenant> --reason "..." [--as <user>] [--print-url]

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


def open_link(args):
	tenants = registry.load()
	if args.tenant not in tenants:
		die(f"unknown tenant {args.tenant!r}")
	t = tenants[args.tenant]
	if len((args.reason or "").strip()) < 3:
		die("a reason is required (it is shown to an impersonated user)")
	kid, key = load_key()
	payload, token = mint(t["site_name"], args.reason, args.as_user, kid, key)
	url = f"https://{t['site_name']}/api/method/estate_ops.master.enter?token={token}"
	entry = {"at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "by": getpass.getuser(), "tenant": t["id"],
	         "site": t["site_name"], "as": payload["as"], "reason": payload["reason"], "nonce": payload["nonce"]}
	with open(STACK / "master-actions.jsonl", "a") as f:
		f.write(json.dumps(entry) + "\n")
	print(url)
	print(f"valid {LIFETIME} s, once. Logged in {STACK / 'master-actions.jsonl'}.", file=sys.stderr)


def main(argv=None):
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	sub = ap.add_subparsers(dest="cmd", required=True)
	k = sub.add_parser("keygen")
	k.add_argument("--kid", default=f"master-{dt.date.today():%Y}-1")
	o = sub.add_parser("open")
	o.add_argument("tenant")
	o.add_argument("--reason", required=True)
	o.add_argument("--as", dest="as_user")
	args = ap.parse_args(argv)
	keygen(args.kid) if args.cmd == "keygen" else open_link(args)


if __name__ == "__main__":
	main()
