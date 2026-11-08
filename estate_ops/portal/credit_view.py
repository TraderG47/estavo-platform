"""The credit line shown next to the balance (portal and WhatsApp)."""

from frappe.utils import formatdate

from estate_ops.billing import credit as credit_mod
from estate_ops.utils.money import naira


def credit_line(customer: str) -> str:
	"""e.g. "Credit ₦69,000, covers you to the end of February", or "" with no credit."""
	amount = credit_mod.credit(customer)
	if amount <= 0:
		return ""
	until = credit_mod.covers_to(customer)
	if until:
		return f"Credit {naira(amount)}, covers you to the end of {formatdate(until, 'MMMM')}"
	return f"Credit {naira(amount)} (less than one month's charges)"
