"""Which billing accounts (Customers) a logged-in portal user may see.

* A **Primary Resident** or the **Deputy** sees the account of the unit they occupy.
* A **landlord** (Building owner contact) sees their own owner-billed account.
* Household/Staff members and Former Residents see nothing.

Receipt, statement and pay pages all go through `require_account`, so opening
anyone else's record is refused in one place.
"""

import frappe

from estate_ops.portal import landlord
from estate_ops.whatsapp.contacts import active_customer_for_contact
from estate_ops.utils import ownership

RESIDENT, LANDLORD = "Resident", "Landlord"


def _is_former(contact: str) -> bool:
	return frappe.db.get_value("Contact", contact, "estate_resident_status") == "Former Resident"


def accounts_for_user(user: str | None = None) -> list[dict]:
	"""[{contact, customer, kind}] the user may see. Empty for Guests/others."""
	user = user or frappe.session.user
	if user == "Guest":
		return []
	from estate_ops.portal.context import is_key_resident

	out, seen = [], set()
	for contact in frappe.get_all("Contact", filters={"user": user}, pluck="name", order_by="creation asc"):
		if _is_former(contact):
			continue
		customer = active_customer_for_contact(contact)
		if customer and is_key_resident(contact, customer) and not frappe.db.get_value("Customer", customer, "moved_out"):
			if customer not in seen:
				seen.add(customer)
				out.append({"contact": contact, "customer": customer, "kind": RESIDENT})
		for owner_customer in frappe.get_all("Building", filters={"owner_contact": contact, "owner_customer": ["is", "set"]}, pluck="owner_customer"):
			if owner_customer not in seen:
				seen.add(owner_customer)
				out.append({"contact": contact, "customer": owner_customer, "kind": LANDLORD})
		for row in landlord.owned_units(contact):
			if row.customer not in seen:
				seen.add(row.customer)
				out.append({"contact": contact, "customer": row.customer, "kind": LANDLORD})
	return out


def require_login():
	if frappe.session.user == "Guest":
		frappe.redirect("/login?redirect-to=" + (frappe.request.path if frappe.request else "/my-estate"))


def require_account(customer: str | None = None) -> dict:
	"""The account to show. With `customer`, it must be one of the user's own;
	without, the user's first account. Throws PermissionError otherwise."""
	require_login()
	accounts = accounts_for_user()
	if not accounts:
		frappe.throw("This login isn't linked to a resident or landlord account.", frappe.PermissionError)
	if customer is None:
		return accounts[0]
	for account in accounts:
		if account["customer"] == customer:
			return account
	frappe.throw("You don't have access to this record.", frappe.PermissionError)


def payment_instructions(customer: str) -> dict:
	"""The Customer's own dedicated account, if one is set, shown on the pay page and portal only. The estate's bank
	account is never shown: payments go through the pay page so that they are matched as they arrive."""
	number, bank, name = frappe.db.get_value(
		"Customer", customer, ["virtual_account_number", "virtual_account_bank", "virtual_account_name"]
	)
	if number:
		return {"type": "virtual", "name": name, "number": number, "bank": bank, "reference": customer}
	return {"type": "none", "reference": customer}
