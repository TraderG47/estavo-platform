"""A "Payments" connections section on the Customer and Unit records: their Gateway Transactions (every attempt,
including failed and expired ones) and their Payment Entries."""


def customer(data=None, **kwargs):
	data = data or {}
	data.setdefault("fieldname", "customer")
	data.setdefault("non_standard_fieldnames", {})["Payment Entry"] = "party"
	data["non_standard_fieldnames"]["Gateway Transaction"] = "customer"
	data.setdefault("transactions", []).append({"label": "Estate payments", "items": ["Gateway Transaction", "Payment Entry"]})
	return data


def unit(data=None, **kwargs):
	data = data or {}
	data.setdefault("fieldname", "unit")
	data.setdefault("non_standard_fieldnames", {}).update({"Payment Entry": "unit", "Gateway Transaction": "unit"})
	data.setdefault("transactions", []).append({"label": "Payments", "items": ["Gateway Transaction", "Payment Entry"]})
	return data
