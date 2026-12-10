"""The payment processing fee (surcharge) the payer adds on top, ported from v1's wsp_compute_fee.

Squad charges its fee on the GROSS amount actually transferred, so to receive exactly the
net amount the payer transfers

    gross = net / (1 - rate * (1 + vat))

with the base fee capped (the cap is before VAT). When the uncapped gross would push the base
fee above the cap, a flat capped fee is used instead. Everything is worked in kobo integers
(rounded half up to the kobo, as v1 rounds to 2 decimal places)."""

from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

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


PAYSTACK_DEFAULTS = {"fee_percent": 1.5, "fee_flat": 100, "fee_flat_waived_below": 2500, "fee_cap": 2000, "fee_vat_enabled": 0, "fee_vat_percent": 7.5}
SCHEDULE_FIELDS = ("own_fee_schedule", *PAYSTACK_DEFAULTS)


def compute_paystack(net_kobo: int, percent=1.5, flat_kobo: int = 10_000, waiver_kobo: int = 250_000, cap_kobo: int = 200_000, vat_enabled: bool = False, vat_percent=7.5) -> dict:
	"""Paystack's fee, grossed up so the estate receives exactly `net`, in kobo, with the total rounded UP to the naira:

	1. without the flat fee: gross = net / (1 - rate); if that is under the waiver threshold, use it;
	2. otherwise with the flat fee: gross = (net + flat) / (1 - rate);
	3. if gross - net is more than the cap, gross = net + cap;
	4. VAT on the fee (when on) is grossed up the same way: rate, flat and cap are all taken with (1 + VAT).
	Returns {net, base_fee, vat, fee, gross} like `compute`; only `net` ever reduces what the unit owes."""
	net = int(net_kobo)
	percent = Decimal(str(percent if percent not in (None, "") else 0))
	vat_rate = Decimal(str(vat_percent if vat_percent not in (None, "") else 7.5)) / HUNDRED if vat_enabled else Decimal(0)
	rate = percent / HUNDRED * (1 + vat_rate)
	flat = Decimal(int(flat_kobo or 0)) * (1 + vat_rate)
	cap = Decimal(int(cap_kobo or 0)) * (1 + vat_rate)

	def gross_of(extra: Decimal) -> Decimal:
		return Decimal(net) + extra if rate >= 1 else (Decimal(net) + extra) / (1 - rate)

	gross = gross_of(Decimal(0))
	if not int(flat_kobo or 0) == 0 and gross >= Decimal(int(waiver_kobo or 0)):
		gross = gross_of(flat)
	if int(cap_kobo or 0) > 0 and gross - net > cap:
		gross = Decimal(net) + cap
	whole = int((gross / HUNDRED).to_integral_value(rounding=ROUND_CEILING)) * 100  # up to the naira, so the estate never receives less than the net
	fee = whole - net
	base = _round_kobo(Decimal(fee) / (1 + vat_rate))
	return {"net": net, "base_fee": base, "vat": fee - base, "fee": fee, "gross": whole}


def _estate_surcharge(company: str) -> dict:
	"""The old home of the fee schedule: Estate Settings (still used by a Squad account that has none of its own)."""
	from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

	return {
		"percent": float(get_setting(company, "gateway_surcharge_percent") if get_setting(company, "gateway_surcharge_percent") is not None else 1),
		"cap_kobo": to_kobo(get_setting(company, "gateway_surcharge_cap") if get_setting(company, "gateway_surcharge_cap") is not None else 1000),
		"vat_enabled": bool(int(get_setting(company, "surcharge_vat_enabled") if get_setting(company, "surcharge_vat_enabled") is not None else 1)),
		"vat_percent": float(get_setting(company, "surcharge_vat_percent") if get_setting(company, "surcharge_vat_percent") is not None else 7.5),
	}


def snapshot_for_account(row) -> dict | None:
	"""The surcharge snapshot of one gateway account (a dict-like with provider and the fee_* fields), or None when it has no schedule of its own."""
	if not int(row.get("own_fee_schedule") or 0):  # (a blank number cannot mean "none": Frappe stores 0)
		return None
	vat_enabled, vat_percent = bool(int(row.get("fee_vat_enabled") or 0)), float(row.get("fee_vat_percent") if row.get("fee_vat_percent") not in (None, "") else 7.5)
	if row.get("provider") == "Paystack":
		return {
			"model": "paystack", "percent": float(row.fee_percent), "flat_kobo": to_kobo(row.get("fee_flat") or 0), "waiver_kobo": to_kobo(row.get("fee_flat_waived_below") or 0),
			"cap_kobo": to_kobo(row.get("fee_cap") or 0), "vat_enabled": vat_enabled, "vat_percent": vat_percent,
		}
	return {"percent": float(row.fee_percent), "cap_kobo": to_kobo(row.get("fee_cap") or 0), "vat_enabled": vat_enabled, "vat_percent": vat_percent}


def settings_for(company: str) -> dict:
	"""The surcharge settings that apply to a new session (and a session snapshots): the ACTIVE gateway account's own fee schedule,
	because Squad and Paystack charge differently. A Squad account with no schedule of its own falls back to Estate Settings."""
	import frappe

	name = frappe.db.get_value("Estate Settings", company, "active_gateway_account")
	if name:
		row = frappe.db.get_value("Estate Payment Gateway", name, ["provider", *SCHEDULE_FIELDS], as_dict=True)
		snap = snapshot_for_account(row) if row else None
		if snap:
			return snap
	return _estate_surcharge(company)


def compute_with(net_kobo: int, snapshot: dict) -> dict:
	if snapshot.get("model") == "paystack":
		return compute_paystack(net_kobo, snapshot["percent"], snapshot["flat_kobo"], snapshot["waiver_kobo"], snapshot["cap_kobo"], snapshot["vat_enabled"], snapshot["vat_percent"])
	return compute(net_kobo, snapshot["percent"], snapshot["cap_kobo"], snapshot["vat_enabled"], snapshot["vat_percent"])
