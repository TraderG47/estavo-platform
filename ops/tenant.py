#!/usr/bin/env python3
"""Tenant actions of ESTAVO Master on the ops host (spec sections 6 and 10), until the Master console exists.

    ops/tenant.py create-estate-president <tenant> --email E --name "Full Name" [--additional]
    ops/tenant.py create-estate-admin <tenant> --email E --name "Full Name" [--additional]

The person gets an e-mail to set their password. A second President or Administrator needs --additional. Each action is
written to the site's Master Action Log. (Phase 3 adds paystack-subaccount, phase 2 whatsapp, phase 6 export.)"""
import argparse
import json
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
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


def main(argv=None):
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	sub = ap.add_subparsers(dest="cmd", required=True)
	for name in ROLE:
		p = sub.add_parser(name)
		p.add_argument("tenant")
		p.add_argument("--email", required=True)
		p.add_argument("--name", required=True)
		p.add_argument("--additional", action="store_true")
	args = ap.parse_args(argv)
	tenants = registry.load()
	if args.tenant not in tenants:
		die(f"unknown tenant {args.tenant!r}")
	t = tenants[args.tenant]
	out = bench_execute(t["site_name"], "estate_ops.onboarding_people.create_json",
	                    {"role": ROLE[args.cmd], "email": args.email, "full_name": args.name, "company": t["company"]["name"],
	                     "additional": int(args.additional)})
	line = [x for x in out.splitlines() if x.startswith("{")]
	print(line[-1] if line else out.strip())


if __name__ == "__main__":
	main()
