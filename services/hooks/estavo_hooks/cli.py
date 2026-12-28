"""Commands run inside the estavo-hooks container by ops/tenant.py (ESTAVO Master; spec 6 and 9.5). Output never includes a key.

    python -m estavo_hooks.cli subaccount-create <tenant> --business-name N --bank-code C --account-number A [--confirm-name NAME]
        without --confirm-name: asks the bank who holds the account (GET /bank/resolve) and creates nothing;
        with it: the name must match what the bank answered, then the subaccount is created
    python -m estavo_hooks.cli subaccount-refresh <tenant>     # reads Paystack's verification state
    python -m estavo_hooks.cli subaccount-set <tenant> --code ACCT_x --reason R [--verified]   # an existing subaccount
    python -m estavo_hooks.cli subaccount-disable|subaccount-enable <tenant> --reason R         # the split's status
    python -m estavo_hooks.cli history <tenant>                # every payment-configuration change, oldest first
    python -m estavo_hooks.cli alerts [--ack ID --note N]      # payments whose split or environment did not match
    python -m estavo_hooks.cli wallet <tenant>                 the client's prepaid subscription credit: balance, activation, entries
    python -m estavo_hooks.cli wallet-credit|wallet-debit <tenant> --category C --amount NAIRA --reason R [--reference REF]
        by hand: credits onboarding_prepayment, topup (a bank transfer recorded with its reference), refund_reversal, adjustment;
        debits adjustment only (every other debit is made by a job)
    python -m estavo_hooks.cli run-jobs [--at YYYY-MM-DDTHH:MM]   the monthly licence credit jobs now (they also run by themselves)
    python -m estavo_hooks.cli paystack-reconcile <tenant> --since YYYY-MM-DD[THH:MM] [--until …] [--apply]
        successful Paystack payments of the tenant that no stored event records (after a restore); lists them, and with --apply re-applies each
        as the event Paystack would have sent (safe to repeat); never changes anything without --apply
    python -m estavo_hooks.cli number-floor <FLX|RCT> <year> <number> --reason R   numbers up to this were issued outside this ledger: never reuse them
    python -m estavo_hooks.cli numbers                         the highest issued FLX and RCT numbers and every floor
    python -m estavo_hooks.cli status | unrouted | retry-forwards | statement [<tenant>]
"""

import argparse
import getpass
import json
import os
import sys

from estavo_hooks import jobs as jobs_mod
from estavo_hooks import licence as licence_mod
from estavo_hooks import wallet as wallet_mod
from estavo_hooks.app import build
from estavo_hooks.paystack import PaystackError
from estavo_hooks.whatsapp import number_conflicts


def norm(name: str) -> str:
	return " ".join((name or "").upper().split())


def mask(number: str) -> str:
	number = str(number or "")
	return ("*" * max(0, len(number) - 4)) + number[-4:]


def need_reason(reason):
	if len((reason or "").strip()) < 3:
		sys.exit("a reason is required (it is kept in the change history)")
	return reason.strip()


def parser():
	ap = argparse.ArgumentParser()
	sub = ap.add_subparsers(dest="cmd", required=True)
	c = sub.add_parser("subaccount-create")
	c.add_argument("tenant")
	c.add_argument("--business-name", required=True)
	c.add_argument("--bank-code", required=True)
	c.add_argument("--account-number", required=True)
	c.add_argument("--confirm-name")
	r = sub.add_parser("subaccount-refresh")
	r.add_argument("tenant")
	s = sub.add_parser("subaccount-set")
	s.add_argument("tenant")
	s.add_argument("--code", required=True)
	s.add_argument("--verified", action="store_true")
	s.add_argument("--reason", default="")
	for name in ("subaccount-disable", "subaccount-enable"):
		d = sub.add_parser(name)
		d.add_argument("tenant")
		d.add_argument("--reason", default="")
	rc = sub.add_parser("paystack-reconcile")
	rc.add_argument("tenant")
	rc.add_argument("--since", required=True)
	rc.add_argument("--until", default="")
	rc.add_argument("--apply", action="store_true")
	nf = sub.add_parser("number-floor")
	nf.add_argument("kind", choices=["FLX", "RCT"])
	nf.add_argument("year", type=int)
	nf.add_argument("number", type=int)
	nf.add_argument("--reason", required=True)
	nf.add_argument("--by", default="")
	sub.add_parser("numbers")
	rj = sub.add_parser("run-jobs")
	rj.add_argument("--at", help="a Lagos time to run as, for a catch-up or a check (default now)")
	w = sub.add_parser("wallet")
	w.add_argument("tenant")
	for name in ("wallet-credit", "wallet-debit"):
		x = sub.add_parser(name)
		x.add_argument("tenant")
		x.add_argument("--category", required=True)
		x.add_argument("--amount", required=True, type=float)
		x.add_argument("--reason", default="")
		x.add_argument("--reference", default="")
		x.add_argument("--by", default="", help="who is making the entry (the host user, passed by ops/tenant.py)")
	hs = sub.add_parser("history")
	hs.add_argument("tenant")
	al = sub.add_parser("alerts")
	al.add_argument("--ack", type=int)
	al.add_argument("--note", default="")
	sub.add_parser("status")
	sub.add_parser("unrouted")
	sub.add_parser("retry-forwards")
	sub.add_parser("dva-sync")  # deactivate DVAs past the licence cut-off, re-assign them on renewal (runs hourly anyway)
	ss = sub.add_parser("statements")  # the issued monthly statements and VAT invoices (all clients, or one)
	ss.add_argument("tenant", nargs="?")
	ps_ = sub.add_parser("platform-settings")  # Flexsource's VAT settings and tax number: what is in force, and the history
	ps_.add_argument("--plain", action="store_true", help="a table a person reads, instead of JSON")
	pt = sub.add_parser("platform-setting")  # change one (dated; applies from the effective day, never to a month already begun)
	pt.add_argument("key")
	pt.add_argument("value")
	pt.add_argument("--effective", help="YYYY-MM-DD (default: the 1st of next month; for the first value of a key, today)")
	pt.add_argument("--reason", default="")
	pt.add_argument("--by", default="", help="who is making the change (the host user, passed by ops/tenant.py)")
	wu = sub.add_parser("wa-usage")  # a tenant's WhatsApp usage for a month and what it costs (nothing is posted)
	wu.add_argument("tenant")
	wu.add_argument("period", help="YYYY-MM")
	sub.add_parser("renewals-due")  # paid invoices whose licence has not been renewed yet (ops/license.py renew-paid reads this)
	rd = sub.add_parser("renewal-done")
	rd.add_argument("number")
	rd.add_argument("--serial", required=True)
	ip = sub.add_parser("invoice-paid")  # the Master records a bank transfer against a renewal or maintenance invoice
	ip.add_argument("number")
	ip.add_argument("--reference", required=True)
	ip.add_argument("--by", default="")
	pl = sub.add_parser("platform-ledger")  # Flexsource's books for a month: credit received, income, VAT payable
	pl.add_argument("period", help="YYYY-MM")
	st = sub.add_parser("statement")
	st.add_argument("tenant", nargs="?")
	return ap


def run(h, argv, by=None) -> object:
	"""The command's answer as data (main prints it as JSON). `h` is the Hooks object."""
	a = parser().parse_args(argv)
	by = by or os.environ.get("ESTAVO_OPERATOR") or getpass.getuser()  # the host user ops/tenant.py passes in; getuser() inside the container is only "frappe"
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
		try:  # who holds the account? the bank answers before anything is created (spec 9.5)
			resolved = h.client(env).resolve_account(a.account_number, a.bank_code)
		except PaystackError as e:
			sys.exit(f"refused: the bank account could not be verified ({e})")
		holder = str(resolved.get("account_name") or "")
		if not holder:
			sys.exit("refused: the bank gave no account name for that number")
		if not a.confirm_name:
			return {"tenant": t["id"], "environment": env, "resolved_account_name": holder, "created": False,
			        "next": "check the name is the estate's account, then repeat the command with --confirm-name \"<that name>\""}
		if norm(a.confirm_name) != norm(holder):
			sys.exit(f"refused: --confirm-name does not match the name the bank holds for that account ({holder})")
		data = h.client(env).create_subaccount(a.business_name, a.bank_code, a.account_number, percentage_charge=0,
		                                       description=f"ESTAVO {t['id']}", metadata=json.dumps({"tenant": t["id"]}))
		h.ledger.set_subaccount(t["id"], data["subaccount_code"], bool(data.get("is_verified")), by, env, "active", a.bank_code,
		                        a.account_number, holder, f"created; the bank confirmed the account name: {holder}")
		return {"tenant": t["id"], "environment": env, "subaccount": data["subaccount_code"], "verified": bool(data.get("is_verified")),
		        "account_name": holder, "account": mask(a.account_number), "created": True}
	if a.cmd == "subaccount-refresh":
		t = tenant(a.tenant)
		env = h.env_of(t)
		cur = h.ledger.subaccount(t["id"], env) or sys.exit(f"{t['id']} has no {env} subaccount")
		data = h.client(env).subaccount(cur["code"])
		if bool(data.get("is_verified")) != bool(cur["verified"]):
			h.ledger.change_subaccount(t["id"], env, by, "refreshed from Paystack", verified=bool(data.get("is_verified")))
		return {"tenant": t["id"], "environment": env, "subaccount": cur["code"], "verified": bool(data.get("is_verified"))}
	if a.cmd == "subaccount-set":
		t = tenant(a.tenant)
		env = h.env_of(t)
		reason = need_reason(a.reason)
		cur = h.ledger.subaccount(t["id"], env)
		h.ledger.set_subaccount(t["id"], a.code, a.verified, by, env, "active", (cur or {}).get("bank_code") or "",
		                        (cur or {}).get("account_number") or "", (cur or {}).get("account_name") or "", reason)
		return {"tenant": t["id"], "environment": env, "subaccount": a.code, "verified": a.verified}
	if a.cmd in ("subaccount-disable", "subaccount-enable"):
		t = tenant(a.tenant)
		env = h.env_of(t)
		status = "disabled" if a.cmd == "subaccount-disable" else "active"
		if not h.ledger.subaccount(t["id"], env):
			sys.exit(f"{t['id']} has no {env} subaccount")
		h.ledger.change_subaccount(t["id"], env, by, need_reason(a.reason), status=status)
		return {"tenant": t["id"], "environment": env, "split_status": status}
	if a.cmd == "paystack-reconcile":
		t = tenant(a.tenant)
		return h.reconcile(t["id"], a.since, apply=a.apply, until=a.until)
	if a.cmd == "number-floor":
		try:
			h.ledger.set_number_floor(a.kind, a.year, a.number, a.by or by, a.reason)
		except ValueError as e:
			sys.exit(str(e))
		return {"floor": f"{a.kind}-{a.year}", "number": a.number, "highest_issued": h.ledger.highest_numbers().get(f"{a.kind}-{a.year}", 0)}
	if a.cmd == "numbers":
		return {"highest": h.ledger.highest_numbers(), "floors": h.ledger.number_floors()}
	if a.cmd == "run-jobs":
		import datetime as dt
		at = dt.datetime.fromisoformat(a.at).replace(tzinfo=jobs_mod.LAGOS) if a.at else None
		return [{"client": c, "environment": e, "done": d} for c, e, d in jobs_mod.run_all(h, at)]
	if a.cmd == "statements":
		t = tenant(a.tenant) if a.tenant else None
		return [{k: r[k] for k in ("client", "environment", "period", "invoice_number")} for r in h.ledger.statements(t["id"] if t else None, h.env_of(t) if t else None)]
	if a.cmd == "platform-settings":
		import datetime as dt

		from estavo_hooks import platform_settings as ps_mod
		today = dt.datetime.now(jobs_mod.LAGOS).date()
		snap = ps_mod.snapshot(h.ledger, ps_mod.this_month(), today)
		return ps_mod.plain_text(snap, today) if a.plain else snap
	if a.cmd == "wa-usage":
		from estavo_hooks import wa_usage as wa_mod
		t = tenant(a.tenant)
		payload = licence_mod.payload(h.cfg, t) or {}
		priced = wa_mod.price_month(h.ledger, t["id"], h.env_of(t), a.period, payload.get("terms"), payload.get("plan"))
		return {**priced, "net": str(priced["net"]) if priced["net"] is not None else None, "reason": wa_mod.reason(a.period, priced)}
	if a.cmd == "platform-setting":
		import datetime as dt
		from estavo_hooks import platform_settings as ps_mod
		today = dt.datetime.now(jobs_mod.LAGOS).date()
		if a.effective:
			day = dt.date.fromisoformat(a.effective)
		else:
			day = today if not h.ledger.platform_setting_rows(a.key) else (today.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
		try:
			return ps_mod.set_setting(h.ledger, a.key, a.value, effective_from=day, today=today, by=a.by or by, reason=a.reason)
		except ps_mod.SettingError as e:
			sys.exit(str(e))
	if a.cmd == "invoice-paid":
		import datetime as dt
		from estavo_hooks import renewals as renewals_mod
		out = renewals_mod.settle(h.ledger, a.number, reference=a.reference, by=a.by or by, now=dt.datetime.now(jobs_mod.LAGOS))
		if out is None:
			sys.exit(f"no renewal or maintenance invoice {a.number}")
		return {"number": a.number, **out}
	if a.cmd == "renewals-due":
		from estavo_hooks import renewals as renewals_mod

		out = []
		for r in h.ledger.renewals_waiting():
			row = {k: r[k] for k in ("number", "client", "environment", "kind", "covers_from", "covers_to")}
			inv = h.ledger.renewal_invoice_by_number(r["number"])
			rcp = h.ledger.query("select number from receipts where entry_id = ?", (renewals_mod.INVOICE_RECEIPT_BASE + inv["id"],)) if inv else []
			out.append({**row, "receipt_number": rcp[0]["number"] if rcp else ""})
		return out
	if a.cmd == "renewal-done":
		return {"number": a.number, "recorded": h.ledger.mark_renewal_done(a.number, a.serial, by)}
	if a.cmd == "platform-ledger":
		from estavo_hooks import statements as statements_mod
		return {k: (round(v / 100, 2) if k != "period" and k != "invoices" else v) for k, v in statements_mod.platform_report(h.ledger, a.period).items()}
	if a.cmd == "wallet":
		t = tenant(a.tenant)
		found = licence_mod.payload(h.cfg, t) or {}
		return wallet_mod.summary(h.ledger, t["id"], h.env_of(t), found.get("plan"), found.get("terms"), limit=50)
	if a.cmd in ("wallet-credit", "wallet-debit"):
		t = tenant(a.tenant)
		kind = "credit" if a.cmd == "wallet-credit" else "debit"
		if a.category not in (wallet_mod.HAND_CREDITS if kind == "credit" else wallet_mod.HAND_DEBITS):
			sys.exit(f"by hand a {kind} may only be one of {wallet_mod.HAND_CREDITS if kind == 'credit' else wallet_mod.HAND_DEBITS}")
		if len((a.reason or "").strip()) < 3:
			sys.exit("a reason is required (it is kept with the entry)")
		try:
			entry, created = wallet_mod.post(h.ledger, t["id"], h.env_of(t), kind, a.category, a.amount, reference=a.reference, reason=a.reason, by=a.by or by)
		except wallet_mod.WalletError as e:
			sys.exit(f"refused: {e}")
		return {"entry": wallet_mod.view(entry), "created": created, "balance": h.ledger.wallet_balance(t["id"], h.env_of(t)) / 100}
	if a.cmd == "history":
		t = tenant(a.tenant)
		return [{"id": r["id"], "at": r["at"], "by": r["by"], "environment": r["environment"], "subaccount": r["code"],
		         "verified": bool(r["verified"]), "status": r["status"], "account_name": r["account_name"],
		         "account": mask(r["account_number"]), "reason": r["reason"]} for r in h.ledger.subaccount_history(t["id"])]
	if a.cmd == "alerts":
		if a.ack is not None:
			if len((a.note or "").strip()) < 3:
				sys.exit("--note is required when acknowledging an alert")
			if not h.ledger.ack_alert(a.ack, by, a.note.strip()):
				sys.exit(f"no alert {a.ack}")
		return h.ledger.open_alerts()
	if a.cmd == "status":
		def row(tid, t):
			env = h.env_of(t)
			sub = h.ledger.subaccount(tid, env) or {}
			return {"environment": env, "subaccount": sub.get("code"), "verified": bool(sub.get("verified")),
			        "split_status": ("disabled" if sub.get("status") == "disabled" else "active") if sub else "not_configured",
			        "licence": h.licence(t).status, "site_credential": bool(h.cfg.site_token(t["site_name"]))}
		return {"keys": h.cfg.key_statuses(), "dva": h.cfg.dva_enabled, "alerts": len(h.ledger.open_alerts()),
		        "tenants": {tid: row(tid, t) for tid, t in tenants.items()},
		        "whatsapp_conflicts": number_conflicts(h.cfg)}  # a number two tenants claim: routed to nobody until fixed
	if a.cmd == "unrouted":
		return h.ledger.unrouted()
	if a.cmd == "retry-forwards":
		return {"forwarded": h.retry_forwards()}
	if a.cmd == "dva-sync":
		return h.sync_dvas()
	return h.ledger.totals(a.tenant)


def main(argv=None):
	out = run(build(), argv)
	print(out if isinstance(out, str) else json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
	main()
