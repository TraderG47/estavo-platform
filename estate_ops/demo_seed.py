"""Seed data for the staging tenants (spec phase 7): a made-up estate, no real residents.

Only on a staging site (site config `estavo_staging`, written by provisioning from the registry). Idempotent: a seeded
site is recognised by its first demo building and left alone. Every person is fictional: no phone numbers, email
addresses under `demo.estavo.invalid` (never delivered), not verified and not opted in to WhatsApp, so nothing is ever
sent to them even on a staging tenant that carries a real number.

    bench --site <site> execute estate_ops.demo_seed.seed --kwargs "{'company': '<Company>'}"
"""

import frappe
from frappe.utils import add_days, today

DOMAIN = "demo.estavo.invalid"
FIRST = ["Adaeze", "Bayo", "Chidi", "Damilola", "Emeka", "Folake", "Gbenga", "Halima", "Ifeoma", "Jide", "Kemi", "Lanre",
	"Musa", "Ngozi", "Obinna", "Funmi", "Segun", "Tolu", "Uche", "Yetunde", "Zainab", "Kunle", "Amaka", "Tunde"]
LAST = ["Demo-Adeyemi", "Demo-Okafor", "Demo-Bello", "Demo-Eze", "Demo-Ogunleye", "Demo-Nwosu", "Demo-Lawal", "Demo-Obi"]

# (building name, building type, unit type, units, owner-occupied share as every n-th unit)
LAYOUTS = {
	"estate": [
		("Demo Close", "Standalone", "Standalone", 6, 2),
		("Demo Terrace A", "Terrace", "Terrace unit", 6, 3),
		("Demo Court", "Flats", "Flat", 8, 4),
	],
	"rental": [
		("Demo Apartments", "Flats", "Flat", 8, 0),
		("Demo Mews", "Terrace", "Terrace unit", 4, 0),
	],
}


def is_staging() -> bool:
	return bool(frappe.conf.get("estavo_staging"))


def seeded(company: str) -> bool:
	return bool(frappe.db.exists("Building", {"company": company, "building_name": ["like", "Demo %"]}))


class People:
	"""Deterministic made-up people: the same seed gives the same names."""

	def __init__(self):
		self.n = 0

	def next(self):
		first, last = FIRST[self.n % len(FIRST)], LAST[(self.n // len(FIRST) + self.n) % len(LAST)]
		self.n += 1
		name = f"{first} {last}"
		customer = frappe.db.get_value("Customer", {"customer_name": name}) or frappe.get_doc(
			{"doctype": "Customer", "customer_name": name, "customer_type": "Individual"}).insert(ignore_permissions=True).name
		email = f"{first}.{last}".lower().replace("-", "") + f"{self.n}@{DOMAIN}"
		contact = frappe.db.get_value("Contact", {"email_id": email}) or frappe.get_doc({
			"doctype": "Contact", "first_name": first, "last_name": last,
			"email_ids": [{"email_id": email, "is_primary": 1}],
			"links": [{"link_doctype": "Customer", "link_name": customer}],
		}).insert(ignore_permissions=True).name
		return customer, contact


def seed(company: str | None = None, bill: bool = True) -> dict:
	if not is_staging():
		frappe.throw("Demo data goes only on a staging site (estavo_staging is not set).", frappe.PermissionError)
	from estate_ops import services

	company = company or frappe.db.get_single_value("Global Defaults", "default_company")
	if seeded(company):
		return {"seeded": False, "reason": "already seeded"}
	from estate_ops.billing.setup import setup_billing

	setup_billing(company)
	frappe.flags.estavo_onboarding = True  # the initial set-up needs no approval (spec 10)
	try:
		people, units = People(), 0
		for building_name, building_type, unit_type, count, owner_every in LAYOUTS[services.tenant_type()]:
			landlord = people.next()
			single = building_type == "Standalone"
			for i in range(1, count + 1):
				owner = people.next() if (single or owner_every) else landlord
				building = frappe.get_doc({
					"doctype": "Building", "company": company, "building_type": building_type,
					"building_name": f"{building_name} {i}" if single else building_name,
					**({"owner_customer": owner[0], "owner_contact": owner[1]} if single else {}),
				})
				if single or i == 1:
					building.insert(ignore_permissions=True)
					current = building.name
				unit = frappe.get_doc({
					"doctype": "Unit", "company": company, "building": current, "unit_type": unit_type,
					"unit_name": f"{building_name} {i}" if single else f"{building_name}, unit {i}",
					**({} if single else {"owner_customer": owner[0], "owner_contact": owner[1]}),
				})
				resident = owner if owner_every and i % owner_every == 0 else people.next()
				unit.append("occupants", {
					"contact": resident[1], "customer": resident[0], "role": "Primary Resident",
					"active_from": add_days(today(), -90), "whatsapp_verified": 0,
				})
				unit.insert(ignore_permissions=True)
				units += 1
	finally:
		frappe.flags.estavo_onboarding = False
	result = {"seeded": True, "units": units, "people": people.n}
	if bill:
		from estate_ops.billing.monthly import generate_monthly_invoices

		result["invoices"] = generate_monthly_invoices(company)["created"]
	return result
