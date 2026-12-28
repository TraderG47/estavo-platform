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
	result["service_records"] = seed_service_records(company)
	if bill:
		from estate_ops.billing.monthly import generate_monthly_invoices

		result["invoices"] = generate_monthly_invoices(company)["created"]
	return result


def seed_service_records(company: str | None = None) -> dict:
	"""One record of each service doctype in a seeded demo estate, so a FORM can be opened (ops/clickthrough.sh does), not just a list.

	A gate, an access code used and one unused, a proposed fine, a levy run (a draft: nothing is billed), an access hold, a move-out and
	a draft announcement. Nothing is sent: no phone numbers, drafts only. Idempotent (a record already there is left alone); a record that
	cannot be made is named in `skipped` rather than stopping the rest. Staging only."""
	if not is_staging():
		frappe.throw("Demo data goes only on a staging site (estavo_staging is not set).", frappe.PermissionError)
	from datetime import timedelta

	from frappe.utils import add_to_date, now_datetime

	company = company or frappe.db.get_single_value("Global Defaults", "default_company")
	units = frappe.get_all("Unit", filters={"company": company}, pluck="name", order_by="name", limit=3)
	if not units:
		return {"created": [], "skipped": ["no units: seed the estate first"]}
	made, skipped = [], []
	frappe.flags.estavo_onboarding = True

	def make(label, exists, build):
		if exists:
			return
		try:
			frappe.db.savepoint("service_seed")
			build()
			made.append(label)
		except Exception as error:
			frappe.db.rollback(save_point="service_seed")
			skipped.append(f"{label}: {str(error)[:120]}")

	def customer_of(unit):
		rows = frappe.get_all("Unit Occupant", filters={"parent": unit}, fields=["customer"], limit=1)
		return rows[0].customer if rows else None

	def gate():
		frappe.get_doc({"doctype": "Gate", "gate_name": "Demo Main Gate", "company": company, "gate_type": "Physical"}).insert(ignore_permissions=True)

	def code(used):
		now = now_datetime()
		doc = frappe.get_doc({"doctype": "Access Code", "code_type": "Standard", "unit": units[0], "visitor": "Demo Visitor (used)" if used else "Demo Visitor (unused)",
			"valid_from": now, "valid_to": now + timedelta(hours=12), "company": company})
		if used:
			doc.append("uses", {"used_on": now, "headcount": 1, "gate": "Demo Main Gate"})
		doc.insert(ignore_permissions=True)

	def fine():
		if not frappe.db.exists("Infraction Type", "Demo offence"):
			frappe.get_doc({"doctype": "Infraction Type", "offence_type": "Demo offence"}).insert(ignore_permissions=True)
		frappe.get_doc({"doctype": "Infraction", "unit": units[0], "responsible_customer": customer_of(units[0]), "details": "Demo: made-up incident",
			"incident_on": add_to_date(now_datetime(), days=-2), "offence_type": "Demo offence", "amount": 5000}).insert(ignore_permissions=True)

	def levy():
		item = frappe.db.get_value("Item", {"item_name": ["like", "%Dues%"]}) or frappe.db.get_value("Item", {})
		frappe.get_doc({"doctype": "Levy Run", "company": company, "levy": "Demo levy", "item": item, "amount": 1000, "due_date": add_to_date(today(), days=30),
			"billed_party": "Owner", "target": "All units", "status": "Draft"}).insert(ignore_permissions=True)

	def hold():
		frappe.get_doc({"doctype": "Access Hold", "company": company, "unit": units[-1], "hold_reason": "Other", "requested_by": "Demo estate manager",
			"request_date": today(), "note": "Demo hold"}).insert(ignore_permissions=True)

	def move_out():
		frappe.get_doc({"doctype": "Move Out Request", "company": company, "unit": units[1] if len(units) > 1 else units[0], "expected_date": add_to_date(today(), days=30),
			"move_type": "Household"}).insert(ignore_permissions=True)

	def notice():
		frappe.get_doc({"doctype": "Estate Notice", "type": "Announcement", "company": company, "subject": "Demo announcement", "detail": "A made-up draft. Nothing is sent.",
			"status": "Draft"}).insert(ignore_permissions=True)

	try:
		make("Gate", frappe.db.exists("Gate", "Demo Main Gate"), gate)
		make("Access Code (used)", frappe.db.exists("Access Code", {"company": company, "visitor": "Demo Visitor (used)"}), lambda: code(True))
		make("Access Code (unused)", frappe.db.exists("Access Code", {"company": company, "visitor": "Demo Visitor (unused)"}), lambda: code(False))
		make("Infraction", frappe.db.exists("Infraction", {"company": company, "details": "Demo: made-up incident"}), fine)
		make("Levy Run", frappe.db.exists("Levy Run", {"company": company, "levy": "Demo levy"}), levy)
		make("Access Hold", frappe.db.exists("Access Hold", {"company": company, "note": "Demo hold"}), hold)
		make("Move Out Request", frappe.db.exists("Move Out Request", {"company": company, "status": ["!=", "Cancelled"]}), move_out)
		make("Estate Notice", frappe.db.exists("Estate Notice", {"company": company, "subject": "Demo announcement"}), notice)
	finally:
		frappe.flags.estavo_onboarding = False
	return {"created": made, "skipped": skipped}
