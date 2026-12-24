"""The prepaid subscription credit a client holds with Flexsource (licence wallet spec sections 3 and 8; internally "wallet").

It is Flexsource's own prepaid fees only: a client's money settles to the client's subaccount and never passes through here
(Paystack's no-escrow rule). The ledger is append-only and per client and environment; an entry with a reference is posted once
however often it is posted again."""

from estate_ops.licensing import billing

from estavo_hooks import platform_settings as ps

CREDITS = ("onboarding_prepayment", "sweep", "topup", "refund_reversal", "adjustment")
DEBITS = ("subscription", "whatsapp", "onboarding_fee", "true_up", "overage", "vat", "refund", "rent_fee_offline", "adjustment")
HAND_CREDITS = ("onboarding_prepayment", "topup", "refund_reversal", "adjustment")  # what the Master may enter by hand
HAND_DEBITS = ("adjustment",)  # every other debit is made by a job, never by hand


class WalletError(ValueError):
	pass


def post(ledger, client: str, environment: str, kind: str, category: str, naira, *, reference: str = "", reason: str = "", by: str = "", at: float | None = None) -> tuple:
	"""(entry, created): one ledger entry. Amounts are naira in, whole kobo stored; never zero or negative."""
	if kind not in ("credit", "debit"):
		raise WalletError("kind is credit or debit")
	if category not in (CREDITS if kind == "credit" else DEBITS):
		raise WalletError(f"{category!r} is not a {kind} category")
	amount = billing.to_kobo(naira)
	if amount <= 0:
		raise WalletError("the amount must be above zero")
	if category == "adjustment" and len((reason or "").strip()) < 3:
		raise WalletError("an adjustment needs a reason")
	return ledger.add_wallet_entry(client, environment, kind, category, amount, reference.strip(), (reason or "").strip(), by, at)


def view(entry: dict) -> dict:
	return {"id": entry["id"], "at": entry["at"], "kind": entry["kind"], "category": entry["category"], "amount": billing.to_naira(entry["amount"]),
	        "reference": entry["reference"], "reason": entry["reason"], "by": entry["by"]}


def negative_since(ledger, client: str, environment: str) -> str | None:
	"""The Lagos date on which the credit last went below zero and has stayed there (the day grace started), or None when it is not negative."""
	import datetime as dt
	import zoneinfo

	running, since = 0, None
	for e in sorted(ledger.wallet_entries(client, environment, 100_000), key=lambda e: e["id"]):
		before = running
		running += e["amount"] if e["kind"] == "credit" else -e["amount"]
		if before >= 0 > running:
			since = e["at"]
		elif running >= 0:
			since = None
	if running >= 0 or since is None:
		return None
	return dt.datetime.fromtimestamp(since, zoneinfo.ZoneInfo("Africa/Lagos")).date().isoformat()


def summary(ledger, client: str, environment: str, plan: str | None, terms: dict | None, *, limit: int = 25) -> dict:
	"""The client's credit as its staff and the Master see it. Amounts in naira. `activated` is the onboarding rule: a Flow licence
	works once the required prepayment has arrived; every other licence (and one from before plans) is not held back by it."""
	terms = ps.gross_terms(terms, ps.vat_for(ledger, ps.this_month()))  # what the client will really be debited, VAT included
	balance = ledger.wallet_balance(client, environment)
	units = ledger.unit_report(client, environment)
	counted = units["peak"] if units else None
	required = billing.required_prepayment(plan, terms)
	prepaid = ledger.wallet_total(client, environment, "credit", "onboarding_prepayment")
	return {
		"environment": environment, "plan": plan, "balance": billing.to_naira(balance),
		"expected_monthly_charge": billing.expected_monthly_charge(plan, terms, counted),
		"target_balance": billing.target_balance(plan, terms, counted),
		"negative_since": negative_since(ledger, client, environment),
		"required_prepayment": required, "prepaid": billing.to_naira(prepaid),
		"activated": plan != "flow" or prepaid >= billing.to_kobo(required),
		"topup_request": ({"period": req["period"], "gap": billing.to_naira(req["gap"])} if (req := ledger.topup_request(client, environment)) else None),
		"units": ({k: units[k] for k in ("period", "count_on_first", "peak", "licensed_units", "above_months")} if units else None),
		"entries": [view(e) for e in ledger.wallet_entries(client, environment, limit)],
	}
