#!/usr/bin/env python3
"""Outgoing e-mail for the ESTAVO sites (Brevo SMTP), from one credentials file you create.

    ops/mail.py apply                  give every active tenant site and the console a default outgoing Email Account
    ops/mail.py test <to> [<site>]     send one test message from a site (default: the first tenant)

The file is ~/estavo-stack/secrets/sites/smtp.env (mode 600), one NAME=value per line:
    SMTP_HOST=smtp-relay.brevo.com
    SMTP_PORT=587
    SMTP_LOGIN=<your Brevo SMTP login>
    SMTP_KEY=<your Brevo SMTP key>
    SMTP_FROM=<a sender address verified in Brevo>
It is read inside the backend container (the sites' secrets folder is mounted there); no value is ever printed or passed as an argument."""
import json
import os
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "ops"))
import registry  # noqa: E402

BENCH = os.environ.get("ESTAVO_BENCH", "billing-main")
STACK = pathlib.Path(os.environ.get("ESTAVO_STACK", pathlib.Path.home() / "estavo-stack"))
PATH = "/run/estavo-secrets/smtp.env"


def die(msg):
	print(msg, file=sys.stderr)
	sys.exit(1)


def sites() -> list:
	found = [t["site_name"] for t in registry.load().values() if t["bench"] == BENCH and t.get("status", "active") == "active"]
	console = (registry.load_platform().get("console") or {}).get("site_name")
	return found + ([console] if console else [])


def run(site: str, method: str, kwargs: dict) -> str:
	out = subprocess.run([str(REPO / "ops/stack.sh"), "exec", "-T", "backend", "bench", "--site", site, "execute", method, "--kwargs", json.dumps(kwargs)],
	                     capture_output=True, text=True)
	text = (out.stdout or "") + (out.stderr or "")
	lines = [l for l in text.strip().splitlines() if l.strip()]
	return ("ok: " if out.returncode == 0 else "FAILED: ") + (lines[-1][:240] if lines else "no output")


def mode_ok() -> str | None:
	p = STACK / "secrets/sites/smtp.env"
	if not p.exists():
		return f"{p} does not exist yet (the format is in `ops/mail.py --help`)"
	if p.stat().st_mode & 0o077:
		return f"{p} must be mode 600 (chmod 600 it)"
	return None


def main(argv=None):
	a = list(sys.argv[1:] if argv is None else argv)
	if not a or a[0] in ("-h", "--help"):
		print(__doc__)
		return
	problem = mode_ok()
	if problem:
		die(problem)
	if a[0] == "apply":
		for s in sites():
			print(f"{s}: {run(s, 'estate_ops.mailsetup.apply', {'path': PATH})}")
	elif a[0] == "test" and len(a) >= 2:
		site = a[2] if len(a) > 2 else sites()[0]
		print(f"{site}: {run(site, 'estate_ops.mailsetup.send_test', {'to': a[1]})}")
	else:
		die("usage: ops/mail.py apply | test <to> [<site>]")


if __name__ == "__main__":
	main()
