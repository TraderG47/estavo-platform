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

	if a.cmd == "subaccount-create":
		t = tenant(a.tenant)
		if h.ledger.subaccount(t["id"]):
			sys.exit(f"{t['id']} already has a subaccount: {h.ledger.subaccount(t['id'])['code']}")
		data = h.paystack.create_subaccount(a.business_name, a.bank_code, a.account_number, percentage_charge=0,
		                                    description=f"ESTAVO {t['id']}", metadata=json.dumps({"tenant": t["id"]}))
		h.ledger.set_subaccount(t["id"], data["subaccount_code"], bool(data.get("is_verified")), by)
		out = {"tenant": t["id"], "subaccount": data["subaccount_code"], "verified": bool(data.get("is_verified"))}
	elif a.cmd == "subaccount-refresh":
		t = tenant(a.tenant)
		cur = h.ledger.subaccount(t["id"]) or sys.exit(f"{t['id']} has no subaccount")
		data = h.paystack.subaccount(cur["code"])
		if bool(data.get("is_verified")) != bool(cur["verified"]):
			h.ledger.set_subaccount(t["id"], cur["code"], bool(data.get("is_verified")), by)
		out = {"tenant": t["id"], "subaccount": cur["code"], "verified": bool(data.get("is_verified"))}
	elif a.cmd == "subaccount-set":
		t = tenant(a.tenant)
		h.ledger.set_subaccount(t["id"], a.code, a.verified, by)
		out = {"tenant": t["id"], "subaccount": a.code, "verified": a.verified}
	elif a.cmd == "status":
		out = {"key": h.cfg.key_mode(), "dva": h.cfg.dva_enabled, "tenants": {
			tid: {"subaccount": (h.ledger.subaccount(tid) or {}).get("code"), "verified": bool((h.ledger.subaccount(tid) or {}).get("verified")),
			      "licence": h.licence(t).status, "site_credential": bool(h.cfg.site_token(t["site_name"]))} for tid, t in tenants.items()}}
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
