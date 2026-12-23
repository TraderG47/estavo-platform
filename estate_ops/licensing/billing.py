"""The arithmetic of the licence credit (licence wallet spec sections 2-5): what a client's month costs, what it must prepay to start,
and the balance the sweep refills towards. Pure Python, no Frappe: estavo-hooks and the site use the same code. Amounts are naira
(numbers) in and out, with `to_kobo` for the ledger, which keeps whole kobo."""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal


def to_kobo(naira) -> int:
	"""Whole kobo, half a kobo rounded up, exactly (binary floats would turn 1234.565 into 123456)."""
	return int((Decimal(str(naira)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def to_naira(kobo: int) -> float:
	return round(kobo / 100, 2)


def billable_units(terms: dict, counted: int | None) -> int:
	"""The units a month is billed on: the count (occupied units, or all declared per the rule) with the licensed number as the floor.
	Units are never refused; above the licensed number they are billed (spec 2a)."""
	return max(int(counted or 0), int(terms["licensed_units"]))


def expected_monthly_charge(plan: str | None, terms: dict | None, counted: int | None = None) -> float:
	"""A month's subscription in naira, debited from the credit on the 1st. Only the Flow plan has one; Annual and Own are invoiced
	for their term or maintenance and use the credit only for metered costs and overage."""
	if plan != "flow" or not terms:
		return 0.0
	units = billable_units(terms, counted)
	basis = terms["billing_basis"]
	if basis == "flat":
		return float(terms["flat_monthly_charge"])
	rate = terms["unit_price"] if basis == "per_unit" else terms["rent_fee_minimum_per_unit"]  # rentals: the floor; the fee itself is swept
	return round(max(float(terms["minimum_monthly_charge"]), units * float(rate)), 2)


def required_prepayment(plan: str | None, terms: dict | None) -> float:
	"""What a Flow client pays into the credit before the licence activates: the onboarding fee plus the prepaid months (a rental
	business prepays one month's expected rent fee, as a deposit against offline rent fees)."""
	if plan != "flow" or not terms:
		return 0.0
	months = 1 if terms["billing_basis"] == "percent_of_rent" else int(terms["prepay_months_at_onboarding"])
	return round(float(terms["onboarding_fee"]) + months * expected_monthly_charge(plan, terms), 2)


def target_balance(plan: str | None, terms: dict | None, counted: int | None = None) -> float:
	"""The balance the sweep refills towards: next month's charge (for `wallet_target_months`) plus the buffer."""
	if plan != "flow" or not terms:
		return 0.0
	return round(int(terms["wallet_target_months"]) * expected_monthly_charge(plan, terms, counted) + float(terms["wallet_buffer"]), 2)


def sweep_share_kobo(plan: str | None, terms: dict | None, amount_kobo: int, balance_kobo: int, pending_kobo: int = 0,
                     counted: int | None = None, rent_kobo: int | None = None) -> int:
	"""Flexsource's share of one online payment, in kobo (spec 5). Never more than the cap, never from a plan without a sweep.
	per_unit: min(cap x amount, what is still missing from the target). percent_of_rent: the rent fee on the rent part (at least
	nothing here: the per-unit minimum is a monthly floor, charged on the 1st), not limited by the target. flat: none."""
	if plan != "flow" or not terms or amount_kobo <= 0:
		return 0
	basis = terms["billing_basis"]
	if basis == "flat":
		return 0
	if basis == "percent_of_rent":
		part = amount_kobo if rent_kobo is None else max(0, min(rent_kobo, amount_kobo))
		return min(amount_kobo, int(math.floor(part * float(terms["rent_fee_percent"]) / 100)))
	cap = int(math.floor(amount_kobo * float(terms["sweep_cap_percent"]) / 100))
	missing = max(0, to_kobo(target_balance(plan, terms, counted)) - balance_kobo - pending_kobo)
	return max(0, min(cap, missing))


def unit_rate(plan: str | None, terms: dict | None) -> float:
	"""The monthly price of one more unit: the unit price (per unit), the per-unit minimum (rent), nothing for a flat licence."""
	if plan != "flow" or not terms:
		return 0.0
	return {"per_unit": float(terms["unit_price"]), "percent_of_rent": float(terms["rent_fee_minimum_per_unit"]), "flat": 0.0}[terms["billing_basis"]]


def month_end_extra(plan: str | None, terms: dict | None, count_on_first: int | None, peak: int | None) -> tuple:
	"""(category, naira) the month-end job debits for units beyond what the 1st debited (spec 2a), no proration: a unit added
	mid-month pays for that month once, and removing units before the 1st then adding them back gains nothing, because the peak counts.
	Flow: the units above the 1st's billed number, at the unit rate (category true_up). Annual and Own: the units above the licensed
	number at the overage price (category overage). Flat: nothing."""
	if not terms or plan not in ("flow", "annual", "perpetual"):
		return ("", 0.0)
	if plan == "flow":
		extra = max(0, billable_units(terms, peak) - billable_units(terms, count_on_first))
		return ("true_up", round(extra * unit_rate(plan, terms), 2))
	extra = max(0, int(peak or 0) - int(terms["licensed_units"]))
	return ("overage", round(extra * float(terms["overage_unit_price"]), 2))


# Paystack's local card fee (what a top-up to Flexsource's own account costs): 1.5%, plus 100 naira from 2,500 naira, at most 2,000 naira.
PAYSTACK_PERCENT, PAYSTACK_FLAT_KOBO, PAYSTACK_FLAT_FROM_KOBO, PAYSTACK_CAP_KOBO = 1.5, 10_000, 250_000, 200_000


def paystack_fee_kobo(gross_kobo: int) -> int:
	"""Paystack's fee on a card payment of `gross_kobo`, half a kobo up."""
	fee = int((Decimal(gross_kobo) * Decimal(str(PAYSTACK_PERCENT)) / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
	if gross_kobo >= PAYSTACK_FLAT_FROM_KOBO:
		fee += PAYSTACK_FLAT_KOBO
	return min(fee, PAYSTACK_CAP_KOBO)


def gross_for_net_kobo(net_kobo: int) -> int:
	"""The smallest card payment that leaves `net_kobo` after Paystack's fee (the client pays the fee on top; the full entered amount is
	credited)."""
	candidates = (net_kobo + PAYSTACK_CAP_KOBO,  # the fee is capped
	              math.ceil((net_kobo + PAYSTACK_FLAT_KOBO) / (1 - PAYSTACK_PERCENT / 100)),  # percentage plus the flat 100
	              math.ceil(net_kobo / (1 - PAYSTACK_PERCENT / 100)))  # percentage only (under 2,500)
	valid = [g for g in candidates if g - paystack_fee_kobo(g) >= net_kobo]
	g = min(valid) if valid else net_kobo + PAYSTACK_CAP_KOBO  # the cap always leaves enough
	while g > net_kobo and (g - 1) - paystack_fee_kobo(g - 1) >= net_kobo:
		g -= 1  # the smallest
	return g


def topup_quote(net_naira, bearer: str = "client") -> dict:
	"""What an online top-up of `net_naira` costs: the amount credited, Paystack's fee and the total to pay (all naira)."""
	net = to_kobo(net_naira)
	gross = gross_for_net_kobo(net) if bearer == "client" else net
	return {"credited": to_naira(net), "fee": to_naira(gross - net if bearer == "client" else 0), "total": to_naira(gross), "bearer": bearer,
	        "gross_kobo": gross, "net_kobo": net}
