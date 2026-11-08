"""Amounts shown to residents: the naira sign always, and no kobo when the amount is
a whole number of naira (₦16,000, not ₦16,000.00)."""

from frappe.utils import flt


def naira(amount, currency=None) -> str:
	amount = flt(amount)
	sign = "-" if amount < 0 else ""
	amount = abs(amount)
	if abs(amount - round(amount)) < 0.005:
		return f"{sign}₦{round(amount):,}"
	return f"{sign}₦{amount:,.2f}"
