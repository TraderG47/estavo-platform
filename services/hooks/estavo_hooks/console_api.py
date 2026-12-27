"""What the Master console may read from estavo-hooks (console v1, read-only). Every function here only reads: nothing posts to
the ledger, calls Paystack or changes a setting. They are reached only with the console site's own credential (never a tenant's),
and a tenant's credential cannot reach them."""

import datetime as dt
import json

from estavo_hooks import licence as licence_mod
from estavo_hooks import platform_settings as ps_mod
from estavo_hooks import statements as statements_mod
from estavo_hooks import wallet as wallet_mod
from estate_ops.licensing import billing


def _licence_view(h, tenant) -> dict:
	found = licence_mod.payload(h.cfg, tenant)
	st = h.licence(tenant)
	view = {"status": st.status, "payments_open": st.payments_open, "present": bool(found)}
	if found:
		view["fields"] = {k: v for k, v in found.items() if isinstance(v, (str, int, float, bool)) or v is None}
		view["terms"] = found.get("terms") or {}
	return view


def _summary(h, tenant) -> dict:
	env = h.env_of(tenant)
	found = licence_mod.payload(h.cfg, tenant) or {}
	w = wallet_mod.summary(h.ledger, tenant["id"], env, found.get("plan"), found.get("terms"), limit=10)
	sub = h.ledger.subaccount(tenant["id"], env)
	alerts = [a for a in h.ledger.open_alerts() if a["tenant"] in (tenant["id"], tenant.get("short_code"))]
	return {
		"id": tenant["id"], "site": tenant["site_name"], "name": tenant.get("display_name") or tenant["id"], "type": tenant.get("type"),
		"environment": env, "licence_status": h.licence(tenant).status, "plan": found.get("plan"),
		"balance": w["balance"], "expected_monthly_charge": w["expected_monthly_charge"], "target_balance": w["target_balance"],
		"negative_since": w.get("negative_since"), "activated": w.get("activated"),
		"subaccount": bool(sub), "subaccount_verified": bool(sub and sub["verified"]),
		"split_status": (("disabled" if sub["status"] == "disabled" else "active") if sub else "not_configured"),
		"open_alerts": len(alerts),
	}


def clients(h) -> dict:
	return {"clients": [_summary(h, t) for t in sorted(h.tenants().values(), key=lambda t: t["id"])]}


def client(h, tenant) -> dict:
	"""One client in full: licence fields, the credit with its latest entries, and its documents (numbers only)."""
	env = h.env_of(tenant)
	found = licence_mod.payload(h.cfg, tenant) or {}
	return {
		**_summary(h, tenant),
		"licence": _licence_view(h, tenant),
		"wallet": wallet_mod.summary(h.ledger, tenant["id"], env, found.get("plan"), found.get("terms"), limit=25),
		"statements": [{"period": r["period"], "issued_at": r["issued_at"], "invoice_number": r["invoice_number"]}
		               for r in h.ledger.statements(tenant["id"], env)],
		"invoices": [{"number": r["number"], "kind": r["kind"], "covers_from": r["covers_from"], "paid": r["paid_at"] is not None,
		              "gross": billing.to_naira(json.loads(r["snapshot"])["invoice"]["gross"])}
		             for r in h.ledger.renewal_invoices(tenant["id"], env)],
		"receipts": [{"number": r["number"], "amount": billing.to_naira(json.loads(r["snapshot"])["amount"]),
		              "paid_on": json.loads(r["snapshot"])["paid_on"]} for r in h.ledger.receipts(tenant["id"], env)],
		"alerts": [dict(a) for a in h.ledger.open_alerts() if a["tenant"] in (tenant["id"], tenant.get("short_code"))],
	}


def platform(h, today: dt.date | None = None, period: str | None = None) -> dict:
	"""Flexsource's own settings (VAT and the tax number, with their history), the platform's books for a month, and the open alerts."""
	today = today or dt.date.today()
	period = period or today.strftime("%Y-%m")
	books = {k: (round(v / 100, 2) if k not in ("period", "invoices") else v) for k, v in statements_mod.platform_report(h.ledger, period).items()}
	return {"settings": ps_mod.snapshot(h.ledger, today.replace(day=1), today), "books": books, "alerts": [dict(a) for a in h.ledger.open_alerts()]}
