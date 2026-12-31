#!/usr/bin/env python3
"""Grant and revoke features for a tenant (spec 8.3). Run on the ops host by ESTAVO Master only.

    ops/features.py list                               every feature declared in the release
    ops/features.py show <tenant>                      the registry's grants and what the site verifies
    ops/features.py grant <tenant> <key>...            add to the tenant's grants (runs each one's on_enable)
    ops/features.py revoke <tenant> <key>...           withdraw (the data is kept; granting again resumes)
    ops/features.py ensure <tenant>                    provisioning: a staging tenant without entitlements gets its
                                                       tenant type's base set; any other tenant is refused

Each change signs a complete new entitlements document through ops/license.py (the only code that opens the signing
key), installs it in the site's site_config.json and logs it in ops/tenants/<tenant>.yaml (`entitlements:`): commit
that. A customer tenant (not `staging: true`) needs --confirm --requested-by "<who asked>", like a licence.
"""
import argparse
import json
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "ops"))
import registry  # noqa: E402
from estate_ops.feature_list import BASE, FEATURES  # noqa: E402


def die(msg, code=1):
	print(msg, file=sys.stderr)
	sys.exit(code)


def tenant(tid: str) -> dict:
	tenants = registry.load()
	if tid not in tenants:
		die(f"unknown tenant {tid!r}")
	return tenants[tid]


def bench(site: str, *args) -> str:
	out = subprocess.run([str(REPO / "ops/stack.sh"), "exec", "-T", "backend", "bench", "--site", site, *args],
		capture_output=True, text=True)
	if out.returncode:
		die(f"bench {' '.join(args[:2])} failed on {site}:\n{(out.stderr or out.stdout).strip()[-600:]}")
	return out.stdout


def current(t: dict) -> list:
	grants = registry.current_grants(t)
	return grants if grants is not None else sorted(BASE[t["tenant_type"]])


def sign(t: dict, grants: list, confirm: bool, requested_by: str | None):
	cmd = [sys.executable, str(REPO / "ops/license.py"), "entitlements", t["id"], "--grants", ",".join(sorted(grants))]
	if confirm:
		cmd.append("--confirm")
	if requested_by:
		cmd += ["--requested-by", requested_by]
	if subprocess.run(cmd).returncode:
		die("entitlements were not signed")


def change(args, add: bool):
	t = tenant(args.tenant)
	unknown = [k for k in args.keys if k not in FEATURES]
	if unknown:
		die(f"unknown feature(s): {', '.join(unknown)} (see ops/features.py list)")
	if add:
		blocked = [f"{k}: {FEATURES[k]['blocked']}" for k in args.keys if FEATURES[k].get("blocked")]
		if blocked:
			die("not granted:\n  " + "\n  ".join(blocked))
	before = set(current(t))
	after = before | set(args.keys) if add else before - set(args.keys)
	if after == before and registry.current_grants(t) is not None:
		print(json.dumps({"tenant": t["id"], "grants": sorted(after), "changed": False}))
		return
	sign(t, sorted(after), args.confirm, args.requested_by)
	if t["bench"] == registry_bench():
		for key in sorted(after - before) if add else ():
			bench(t["site_name"], "execute", "estate_ops.features.run_on_enable", "--kwargs", json.dumps({"key": key}))
		if not add:
			bench(t["site_name"], "execute", "estate_ops.features.after_change")


def registry_bench() -> str:
	import os

	return os.environ.get("ESTAVO_BENCH", "billing-main")


def ensure(args):
	t = tenant(args.tenant)
	if registry.current_grants(t) is not None:
		print(json.dumps({"tenant": t["id"], "grants": registry.current_grants(t), "changed": False}))
		return
	if not t.get("staging"):
		die(f"REFUSED: {t['id']} is a customer tenant with no entitlements. Grant its base set explicitly:\n"
		    f"  ops/features.py grant {t['id']} {' '.join(sorted(BASE[t['tenant_type']]))} --confirm --requested-by \"<who asked>\"", 2)
	sign(t, sorted(BASE[t["tenant_type"]]), False, "provisioning (staging base set)")
	if t["bench"] == registry_bench():
		bench(t["site_name"], "execute", "estate_ops.features.after_change")


def main(argv=None):
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	sub = ap.add_subparsers(dest="cmd", required=True)
	sub.add_parser("list")
	sub.add_parser("show").add_argument("tenant")
	for name in ("grant", "revoke"):
		p = sub.add_parser(name)
		p.add_argument("tenant")
		p.add_argument("keys", nargs="+")
		p.add_argument("--confirm", action="store_true")
		p.add_argument("--requested-by")
	sub.add_parser("ensure").add_argument("tenant")
	args = ap.parse_args(argv)
	if args.cmd == "list":
		for key, f in FEATURES.items():
			base = [kind for kind, keys in BASE.items() if key in keys]
			print(f"{key:<20} {f['release']:<10} {'service' if f['service'] else 'feature':<8} base: {', '.join(base) or '-':<14} {f['description']}")
	elif args.cmd == "show":
		t = tenant(args.tenant)
		print(json.dumps({"tenant": t["id"], "registry": registry.current_grants(t)}))
		if t["bench"] == registry_bench():
			line = [x for x in bench(t["site_name"], "execute", "estate_ops.features.status_for_ops").splitlines() if x.startswith("{")]
			print(line[-1] if line else "site: no answer")
	elif args.cmd in ("grant", "revoke"):
		change(args, args.cmd == "grant")
	else:
		ensure(args)


if __name__ == "__main__":
	main()
