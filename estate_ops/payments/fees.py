"""The payment processing fee (surcharge) the payer adds on top, ported from v1's wsp_compute_fee.

Squad charges its fee on the GROSS amount actually transferred, so to receive exactly the
net amount the payer transfers

    gross = net / (1 - rate * (1 + vat))

with the base fee capped (the cap is before VAT). When the uncapped gross would push the base
fee above the cap, a flat capped fee is used instead. Everything is worked in kobo integers
(rounded half up to the kobo, as v1 rounds to 2 decimal places)."""

from decimal import ROUND_HALF_UP, Decimal

HUNDRED = Decimal(100)


def to_kobo(naira) -> int:
	return int((Decimal(str(naira)) * HUNDRED).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def to_naira(kobo: int) -> float:
	return float(Decimal(kobo) / HUNDRED)


def _round_kobo(value: Decimal) -> int:
	return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def compute(net_kobo: int, percent=1, cap_kobo: int = 100_000, vat_enabled: bool = True, vat_percent=7.5) -> dict:
	"""{net, base_fee, vat, fee, gross} in kobo. `fee` = base_fee + vat. The estate receives
	`net` after Squad takes `fee`; only `net` ever reduces what the unit owes."""
	net = int(net_kobo)
	percent = Decimal(str(percent if percent not in (None, "") else 1))
	vat_rate = Decimal(str(vat_percent if vat_percent not in (None, "") else 7.5)) / HUNDRED if vat_enabled else Decimal(0)
	if percent <= 0:
		return {"net": net, "base_fee": 0, "vat": 0, "fee": 0, "gross": net}
	rate = percent / HUNDRED
	cap = Decimal(int(cap_kobo))
	effective = rate * (1 + vat_rate)

	def split(fee_kobo: int, capped: bool) -> dict:
		base = _round_kobo(cap) if capped else _round_kobo(Decimal(fee_kobo) / (1 + vat_rate))
		return {"net": net, "base_fee": base, "vat": fee_kobo - base, "fee": fee_kobo, "gross": net + fee_kobo}

	if effective >= 1:  # absurd settings: additive fee, no circularity
		base = min(Decimal(net) * rate, cap)
		return split(_round_kobo(base * (1 + vat_rate)), capped=Decimal(net) * rate > cap)

	uncapped_gross = Decimal(net) / (1 - effective)
	gross_at_cap = cap / rate
	if uncapped_gross <= gross_at_cap:
		gross = _round_kobo(uncapped_gross)
		return split(gross - net, capped=False)
	return split(_round_kobo(cap * (1 + vat_rate)), capped=True)


def settings_for(company: str) -> dict:
	"""The surcharge settings of an estate, in the shape `compute` takes (and a session snapshots)."""
	from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

	return {
		"percent": float(get_setting(company, "gateway_surcharge_percent") if get_setting(company, "gateway_surcharge_percent") is not None else 1),
		"cap_kobo": to_kobo(get_setting(company, "gateway_surcharge_cap") if get_setting(company, "gateway_surcharge_cap") is not None else 1000),
		"vat_enabled": bool(int(get_setting(company, "surcharge_vat_enabled") if get_setting(company, "surcharge_vat_enabled") is not None else 1)),
		"vat_percent": float(get_setting(company, "surcharge_vat_percent") if get_setting(company, "surcharge_vat_percent") is not None else 7.5),
	}


def compute_with(net_kobo: int, snapshot: dict) -> dict:
	return compute(net_kobo, snapshot["percent"], snapshot["cap_kobo"], snapshot["vat_enabled"], snapshot["vat_percent"])
