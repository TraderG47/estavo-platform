"""Pay options and transfer sessions (design §4.1, §4.4).

`pay_options` works out what a payer may pay for a unit; `start_session` re-validates every
amount on the server, then issues (or reuses) one transfer account under a lock. The amounts a
session was issued with are kept on it: changing the surcharge settings later never touches a
PENDING session."""

import json
import math
import random
import re
import string
from datetime import timedelta

import frappe
from dateutil import parser as dateparser
from dateutil import tz
from frappe.utils import flt, get_system_timezone, now_datetime

from estate_ops.billing import credit as credit_mod
from estate_ops.billing import transfers
from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting, lawma_enabled
from estate_ops.payments import fees, gateway
from estate_ops.payments.providers import GatewayError, get_adapter, provider_label
from estate_ops.utils import account_status as status_mod
from estate_ops.utils import billing
from estate_ops.utils.address import unit_address
from estate_ops.utils import ownership

OPEN = ("PENDING", "MISMATCH")
RENT_PURPOSES = ("rent", "rent_part")  # rent goes to the building's payee, never to the estate's account (rentals R3c)
PURPOSES = ("everything", "restore", "lawma", "custom", "ahead") + RENT_PURPOSES
LABELS = {
	"everything": "Pay everything owed",
	"restore": "Restore services",
	"lawma": "Pay LAWMA only",
	"custom": "Pay another amount",
	"ahead": "Pay ahead",
	"rent": "Pay the rent owed",
	"rent_part": "Pay part of the rent",
}


def units_of(customer: str) -> list:
	"""The units this Customer may see and pay for: where they are the occupant, or the owner (utils/ownership.py)."""
	if not customer:
		return []
	leased = set(frappe.db.sql_list(
		"""select l.unit from `tabLease` l join `tabLease Renter` r on r.parent = l.name where r.customer = %s and l.status in ('Active', 'Expiring', 'Notice served', 'Expired')""", customer))
	return sorted(set(frappe.get_all("Unit", filters={"occupant": customer}, pluck="name")) | set(ownership.units_owned(customer)) | leased)  # a renter's unit is the one they lease


def open_invoices(customer: str, unit: str) -> list:
	"""Unpaid invoices of this Customer for this unit, estate charges oldest first, then LAWMA (the allocation rule)."""
	rows = frappe.get_all(
		"Sales Invoice",
		filters={"customer": customer, "unit": unit, "docstatus": 1, "is_return": 0, "outstanding_amount": [">", 0]},
		fields=["name", "due_date", "posting_date", "outstanding_amount", "charge_kind", "company"],
	)
	rows = [r for r in rows if r.charge_kind != "Rent"]  # rent goes to the building's payee, never to the estate's account: it has its own payment path (rentals/invoicing.py)
	rows += transfers.open_debts(customer, unit=unit)  # a former tenant's balance now on this owner's account
	rows.sort(key=lambda r: (r.charge_kind == "LAWMA", r.due_date, r.posting_date, r.name))
	return rows


def rent_open(customer: str, unit: str) -> list:
	"""Open RENT invoices of this Customer for this unit, oldest first. Empty unless the unit's building has an active payee (rent cannot be paid online without one)."""
	building = frappe.db.get_value("Unit", unit, "building")
	if not building or frappe.db.get_value("Building", building, "payee_status") != "active":
		return []
	rows = frappe.get_all("Sales Invoice", filters={"customer": customer, "unit": unit, "docstatus": 1, "is_return": 0, "outstanding_amount": [">", 0], "charge_kind": "Rent"},
	                      fields=["name", "due_date", "posting_date", "outstanding_amount", "charge_kind", "company"])
	rows.sort(key=lambda r: (r.due_date, r.posting_date, r.name))
	return rows


def _fill(rows, limit_kobo=None) -> list:
	"""Allocate oldest-first from `rows` up to `limit_kobo` (None = everything)."""
	left, out = limit_kobo, []
	for r in rows:
		outstanding = fees.to_kobo(r.outstanding_amount)
		take = outstanding if left is None else min(outstanding, left)
		if take > 0:
			out.append({"invoice": r.name, "amount": fees.to_naira(take)})
		if left is not None:
			left -= take
			if left <= 0:
				break
	return out


def unit_monthly(customer: str, unit: str) -> float:
	"""What this unit is billed to this Customer each month (monthly estate dues + access charge + LAWMA while LAWMA is on)."""
	from estate_ops.billing.monthly import fee_lines

	doc = frappe.get_doc("Unit", unit)
	if not frappe.db.exists("Estate Settings", doc.company):
		return 0.0
	settings = frappe.get_cached_doc("Estate Settings", doc.company)
	return sum(flt(l["amount"]) for l in fee_lines(doc, settings) if billing.billed_customer(unit, l["billed_party"]) == customer)


def monthly_basis(customer: str, unit: str) -> float:
	"""What "a month" is for pay ahead. A Customer billed monthly charges on one unit: that unit's monthly
	charge. A Customer billed on more than one unit: the TOTAL of their monthly charges across those units
	(credit is one pot for the whole account)."""
	per_unit = {u: unit_monthly(customer, u) for u in units_of(customer)}
	billed = {u: m for u, m in per_unit.items() if m > 0}
	return sum(billed.values()) if len(billed) > 1 else per_unit.get(unit, 0.0)


def advance_choices(customer: str, unit: str, company: str) -> list:
	"""[{months, amount}]: amounts that land the Customer's credit on an exact whole number of
	months of their monthly charges (this unit's, or the total across their units), up to the cap (design §4.4)."""
	monthly = fees.to_kobo(monthly_basis(customer, unit))
	if monthly <= 0:
		return []
	cap = gateway.clamp(get_setting(company, "advance_months_cap") or 12, 1, 12)
	held = fees.to_kobo(credit_mod.credit(customer))
	return [{"months": k, "amount": fees.to_naira(k * monthly - held)} for k in range(1, cap + 1) if k * monthly - held > 0]


def restore_amount(customer: str, unit: str, estate_rows) -> float | None:
	"""For a SUSPENDED unit: what restores services (the reactivation threshold, rounded up to the naira)."""
	state = status_mod.get_customer_account_status(customer, unit)
	if state["status"] != "Suspended":
		return None
	suspension = status_mod.open_suspension(unit)
	if suspension:
		need = flt(suspension.required_payment) - status_mod.paid_since(customer, unit, suspension.suspended_on)
	else:
		company = frappe.db.get_value("Unit", unit, "company")
		need = flt(state["total_owed"]) * flt(get_setting(company, "reactivation_min_percent") or 50) / 100
	ceiling = sum(flt(r.outstanding_amount) for r in estate_rows)
	need = min(math.ceil(max(need, 0) - 1e-9), math.floor(ceiling + 1e-9))
	return float(need) if need > 0 else None


def pay_options(customer: str, unit: str) -> dict:
	company = frappe.db.get_value("Unit", unit, "company")
	rows = open_invoices(customer, unit)
	estate = [r for r in rows if r.charge_kind != "LAWMA"]
	lawma = [r for r in rows if r.charge_kind == "LAWMA"]
	owed, owed_lawma = sum(flt(r.outstanding_amount) for r in rows), sum(flt(r.outstanding_amount) for r in lawma)
	minimum = flt(get_setting(company, "min_custom_payment") or 1000)
	options = []
	if owed > 0:
		options.append({"purpose": "everything", "label": LABELS["everything"], "amount": owed})
		restore = restore_amount(customer, unit, estate)
		if restore:
			options.append({"purpose": "restore", "label": LABELS["restore"], "amount": restore})
		if owed_lawma > 0 and lawma_enabled(company):  # no "Pay LAWMA only" while LAWMA is switched off
			options.append({"purpose": "lawma", "label": LABELS["lawma"], "amount": owed_lawma})
		options.append({"purpose": "custom", "label": LABELS["custom"], "amount": None, "min": min(minimum, owed), "max": owed})
	else:
		choices = advance_choices(customer, unit, company)
		if choices:
			options.append({"purpose": "ahead", "label": LABELS["ahead"], "amount": None, "choices": choices})
	rent = sum(flt(r.outstanding_amount) for r in rent_open(customer, unit))
	if rent > 0:  # rent is its own payment, to the building's payee: all of it, or part of it
		options.append({"purpose": "rent", "label": LABELS["rent"], "amount": rent})
		options.append({"purpose": "rent_part", "label": LABELS["rent_part"], "amount": None, "min": min(minimum, rent), "max": rent})
	return {"unit": unit, "unit_label": unit_address(unit), "company": company, "owed": owed, "owed_lawma": owed_lawma, "options": options}


def amount_for(customer: str, unit: str, purpose: str, amount=None) -> float:
	"""The net amount for a purpose, re-validated from scratch (never trusted from the browser)."""
	if purpose not in PURPOSES:
		frappe.throw("Choose what you are paying for.")
	option = next((o for o in pay_options(customer, unit)["options"] if o["purpose"] == purpose), None)
	if option is None:
		frappe.throw("That payment option isn't available for this unit right now.")
	if purpose in ("everything", "restore", "lawma", "rent"):
		return float(option["amount"])
	if amount in (None, ""):
		frappe.throw("Enter an amount.")
	wanted = fees.to_kobo(flt(amount))
	if purpose in ("custom", "rent_part"):
		if wanted < fees.to_kobo(option["min"]) or wanted > fees.to_kobo(option["max"]):
			frappe.throw(f"Enter an amount between ₦{option['min']:,.0f} and ₦{option['max']:,.0f}.")
		return fees.to_naira(wanted)
	if wanted not in {fees.to_kobo(c["amount"]) for c in option["choices"]}:  # pay ahead: whole months only
		frappe.throw("That amount isn't one of the pay-ahead amounts offered for this unit.")
	return fees.to_naira(wanted)


def plan_allocation(customer: str, unit: str, purpose: str, net: float) -> list:
	net_kobo = fees.to_kobo(net)
	if purpose in RENT_PURPOSES:
		return _fill(rent_open(customer, unit), net_kobo)  # rent only, oldest period first
	rows = open_invoices(customer, unit)
	estate = [r for r in rows if r.charge_kind != "LAWMA"]
	lawma = [r for r in rows if r.charge_kind == "LAWMA"]
	if purpose == "ahead":
		return []
	if purpose == "lawma":
		return _fill(lawma, net_kobo)
	if purpose == "restore":
		return _fill(estate, net_kobo)
	return _fill(rows, net_kobo)  # everything / custom: oldest estate charges first, then LAWMA


def quote(company: str, net: float, purpose: str | None = None) -> dict:
	"""The breakdown shown before the payer confirms (naira). Rent carries NO surcharge: the renter pays exactly the rent, and Paystack's fee is borne by the payee's subaccount."""
	if purpose in RENT_PURPOSES:
		return {"net": net, "base_fee": 0.0, "vat": 0.0, "fee": 0.0, "gross": net}
	out = fees.compute_with(fees.to_kobo(net), fees.settings_for(company))
	return {k: fees.to_naira(v) for k, v in out.items()}


# -- starting a session -------------------------------------------------------

def payer_email(customer: str, company: str) -> str:
	"""A real email for Paystack: the payer's own, else the estate's payments email. Placeholder resident
	emails are never sent to Paystack."""
	from estate_ops.email_filter import is_placeholder_email

	contacts = frappe.get_all("Dynamic Link", filters={"link_doctype": "Customer", "link_name": customer, "parenttype": "Contact"}, pluck="parent")
	for contact in contacts:
		for email in frappe.get_all("Contact Email", filters={"parent": contact}, pluck="email_id", order_by="is_primary desc"):
			if email and not is_placeholder_email(email):
				return email
	fallback = get_setting(company, "payments_fallback_email")
	if fallback:
		return fallback
	frappe.throw("The estate has no payments email set. Ask the office to fill in Estate Settings > Payments email.")


def new_reference(unit: str) -> str:
	"""<prefix>-<unit>-<time>-<random>: the prefix is the tenant's short_code, its company abbreviation (spec 6)."""
	from estate_ops.payments.hooks_client import own_prefix

	tag = re.sub(r"[^A-Z0-9]", "", unit.upper())[:16] or "UNIT"
	prefix = own_prefix(frappe.db.get_value("Unit", unit, "company"))
	return f"{prefix}-{tag}-{now_datetime().strftime('%Y%m%d%H%M%S')}-{''.join(random.choices(string.ascii_lowercase + string.digits, k=5))}"


def callback_url() -> str:
	"""Where Paystack's checkout sends the payer back: the page they paid from, which then shows the payment's status."""
	from frappe.utils import get_url

	referer = frappe.get_request_header("Referer") if getattr(frappe.local, "request", None) else None
	base = get_url()
	return referer if referer and referer.startswith(base) else base + "/my-estate/payments"


def record_failed(account, session_fields: dict, reference: str, reason: str) -> None:
	"""Keep a record of a payment session the gateway refused (status FAILED, with the reason)."""
	frappe.get_doc(
		{"doctype": "Gateway Transaction", "our_ref": reference, "status": "FAILED", "gateway_account": account.name, "environment": account.environment,
		 "last_error": reason[:400], "resolved_on": now_datetime(), **session_fields}
	).insert(ignore_permissions=True)
	frappe.db.commit()  # the caller is about to raise: keep the record


def _parse_expiry(value, fallback):
	try:
		parsed = dateparser.parse(str(value))
		if parsed.tzinfo is not None:
			parsed = parsed.astimezone(tz.gettz(get_system_timezone())).replace(tzinfo=None)
		return parsed
	except Exception:
		return fallback


def start_session(customer: str, unit: str, purpose: str, amount=None, user: str | None = None, requested_by_token: bool = False,
                  method: str = "transfer"):
	"""Issue (or reuse) a session: method "transfer" (a one-time account on our page, the default) or "card" (the gateway's
	hosted checkout). Returns the Gateway Transaction document. The Customer row is locked so a double-click or two tabs
	cannot burn a second transfer account."""
	if method not in ("transfer", "card"):
		frappe.throw("Choose transfer or card.")
	if unit not in units_of(customer):
		frappe.throw("That unit isn't on this account.", frappe.PermissionError)
	from estate_ops.licensing import enforce

	enforce.require_payments_open()  # payment cut-off from E - 7 (spec 9.2)
	company = frappe.db.get_value("Unit", unit, "company")
	who = user or frappe.session.user
	state = gateway.availability(company, who, customer if who == "Guest" else None)
	if not state["available"]:
		frappe.throw("Online payment isn't available right now.")
	account = gateway.active_account(company)
	frappe.db.sql("select name from tabCustomer where name = %s for update", customer)  # serialise per payer
	net = amount_for(customer, unit, purpose, amount)
	live = frappe.db.sql(
		"""select name from `tabGateway Transaction` where customer = %s and unit = %s and purpose = %s and gateway_account = %s
		and status in ('PENDING', 'MISMATCH') and expires_at > %s and abs(net_amount - %s) < 0.005
		and ifnull({} , '') != '' order by creation desc limit 1 for update""".format("checkout_url" if method == "card" else "dva_account_number"),
		(customer, unit, purpose, account.name, now_datetime() + timedelta(seconds=60), net),
	)
	if live:
		return frappe.get_doc("Gateway Transaction", live[0][0])

	snapshot = fees.settings_for(company)
	breakdown = ({"net": fees.to_kobo(net), "base_fee": 0, "vat": 0, "gross": fees.to_kobo(net)} if purpose in RENT_PURPOSES  # no surcharge on rent: it all goes to the payee
	             else fees.compute_with(fees.to_kobo(net), snapshot))
	minutes = gateway.clamp(get_setting(company, "transfer_session_minutes") or 40, *gateway.window_limits(account.provider))
	reference = new_reference(unit)
	session_fields = {
		"payment_mode": state["mode"], "company": company, "customer": customer, "unit": unit, "purpose": purpose, "allocation": json.dumps(plan_allocation(customer, unit, purpose, net)),
		"net_amount": fees.to_naira(breakdown["net"]), "base_fee": fees.to_naira(breakdown["base_fee"]), "fee_vat": fees.to_naira(breakdown["vat"]),
		"gross_amount": fees.to_naira(breakdown["gross"]), "settings_snapshot": json.dumps(snapshot),
	}
	meta = {"unit": unit, "purpose": purpose, "gateway_account": account.name, "environment": account.environment,
	        "callback_url": callback_url(), "flexsource_fee_kobo": 0}  # company-paid: 0 (resident-paid fee: phase 3a)
	if purpose in RENT_PURPOSES:  # estavo-hooks takes the payee's subaccount from its own record for this building; the site never names an account
		meta.update(payee_building=frappe.db.get_value("Unit", unit, "building"), rent_kobo=fees.to_kobo(net))
	try:
		dva = get_adapter(account).create_transfer_session(breakdown["gross"], minutes * 60, reference, payer_email(customer, company), metadata=meta, method=method)
	except GatewayError as e:
		record_failed(account, session_fields, reference, str(e))
		frappe.log_error(title=f"{provider_label(account.provider)}: could not issue a transfer account", message=f"{reference}: {e}")
		frappe.throw("We couldn't set up your transfer account just now. Please try again in a few minutes.")
	txn = frappe.get_doc(
		{
			"doctype": "Gateway Transaction", "our_ref": reference, "status": "PENDING", "gateway_account": account.name, "environment": account.environment, **session_fields,
			"dva_account_number": dva.get("account_number"), "dva_account_name": dva.get("account_name"), "dva_bank": dva.get("bank"),
			"checkout_url": dva.get("checkout_url"), "split_note": dva.get("split_note"),
			"expires_at": _parse_expiry(dva.get("expires_at"), now_datetime() + timedelta(minutes=minutes)),
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()
	return txn
