"""Commands run inside the estavo-hooks container by ops/tenant.py (ESTAVO Master; spec 6). Output never includes a key.

    python -m estavo_hooks.cli subaccount-create <tenant> --business-name N --bank-code C --account-number A
    python -m estavo_hooks.cli subaccount-refresh <tenant>     # reads Paystack's verification state
    python -m estavo_hooks.cli subaccount-set <tenant> --code ACCT_x [--verified]   # an existing subaccount
    python -m estavo_hooks.cli status | unrouted | retry-forwards | statement [<tenant>]
"""

import argparse
import getpass
import json
import sys

from estavo_hooks.app import build


def main(argv=None):
	ap = argparse.ArgumentParser()
	sub = ap.add_subparsers(dest="cmd", required=True)
	c = sub.add_parser("subaccount-create")
	c.add_argument("tenant")
	c.add_argument("--business-name", required=True)
	c.add_argument("--bank-code", required=True)
	c.add_argument("--account-number", required=True)
	r = sub.add_parser("subaccount-refresh")
	r.add_argument("tenant")
	s = sub.add_parser("subaccount-set")
	s.add_argument("tenant")
	s.add_argument("--code", required=True)
	s.add_argument("--verified", action="store_true")
	sub.add_parser("status")
	sub.add_parser("unrouted")
	sub.add_parser("retry-forwards")
	sub.add_parser("dva-sync")  # deactivate DVAs past the licence cut-off, re-assign them on renewal (runs hourly anyway)
	st = sub.add_parser("statement")
	st.add_argument("tenant", nargs="?")
	a = ap.parse_args(argv)
	h = build()
	by = getpass.getuser()
	tenants = {t["id"]: t for t in h.tenants().values()}

	def tenant(tid):
		if tid not in tenants:
			sys.exit(f"unknown tenant {tid!r} (not on this bench, or payments.provider is not paystack)")
		return tenants[tid]

	# every subaccount command works in the tenant's own Paystack environment (spec 6, phase 3b)
	if a.cmd == "subaccount-create":
		t = tenant(a.tenant)
		env = h.env_of(t)
		if h.ledger.subaccount(t["id"], env):
			sys.exit(f"{t['id']} already has a {env} subaccount: {h.ledger.subaccount(t['id'], env)['code']}")
		data = h.client(env).create_subaccount(a.business_name, a.bank_code, a.account_number, percentage_charge=0,
		                                       description=f"ESTAVO {t['id']}", metadata=json.dumps({"tenant": t["id"]}))
		h.ledger.set_subaccount(t["id"], data["subaccount_code"], bool(data.get("is_verified")), by, env)
		out = {"tenant": t["id"], "environment": env, "subaccount": data["subaccount_code"], "verified": bool(data.get("is_verified"))}
	elif a.cmd == "subaccount-refresh":
		t = tenant(a.tenant)
		env = h.env_of(t)
		cur = h.ledger.subaccount(t["id"], env) or sys.exit(f"{t['id']} has no {env} subaccount")
		data = h.client(env).subaccount(cur["code"])
		if bool(data.get("is_verified")) != bool(cur["verified"]):
			h.ledger.set_subaccount(t["id"], cur["code"], bool(data.get("is_verified")), by, env)
		out = {"tenant": t["id"], "environment": env, "subaccount": cur["code"], "verified": bool(data.get("is_verified"))}
	elif a.cmd == "subaccount-set":
		t = tenant(a.tenant)
		env = h.env_of(t)
		h.ledger.set_subaccount(t["id"], a.code, a.verified, by, env)
		out = {"tenant": t["id"], "environment": env, "subaccount": a.code, "verified": a.verified}
	elif a.cmd == "status":
		def row(tid, t):
			env = h.env_of(t)
			sub = h.ledger.subaccount(tid, env) or {}
			return {"environment": env, "subaccount": sub.get("code"), "verified": bool(sub.get("verified")),
			        "licence": h.licence(t).status, "site_credential": bool(h.cfg.site_token(t["site_name"]))}
		out = {"keys": h.cfg.key_statuses(), "dva": h.cfg.dva_enabled, "tenants": {tid: row(tid, t) for tid, t in tenants.items()}}
	elif a.cmd == "unrouted":
		out = h.ledger.unrouted()
	elif a.cmd == "retry-forwards":
		out = {"forwarded": h.retry_forwards()}
	elif a.cmd == "dva-sync":
		out = h.sync_dvas()
	else:
		out = h.ledger.totals(a.tenant)
	print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
	main()
