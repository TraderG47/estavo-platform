"""Seed data for the staging tenants (spec phase 7): a made-up estate, no real residents.

Only on a staging site (site config `estavo_staging`, written by provisioning from the registry). Idempotent: a seeded
site is recognised by its first demo building and left alone. Every person is fictional: no phone numbers, email
addresses under `demo.estavo.invalid` (never delivered), not verified and not opted in to WhatsApp, so nothing is ever
sent to them even on a staging tenant that carries a real number.

    bench --site <site> execute estate_ops.demo_seed.seed --kwargs "{'company': '<Company>'}"
"""

import frappe
from frappe.utils import add_days, add_months, today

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


def page_links(seed: int = 0) -> dict:
	"""Real guest links for ops/clickthrough.sh to open: a pay link, a notice link and a rent registration link (staging only; the tokens are made here
	and written to a 0600-style file by ops/tenant.py page-links, never printed). `seed=1` also makes what the links need (a published demo notice with one
	recipient, a lettable unit with a demo invitation); without it only what already exists is used. A link that cannot be made is named in `missing`."""
	if not is_staging():
		frappe.throw("Check links are made only on a staging site (estavo_staging is not set).", frappe.PermissionError)
	import hashlib
	import secrets

	from frappe.utils import add_to_date, now_datetime

	from estate_ops.announcements import links as notice_links
	from estate_ops.portal import paylink

	company = frappe.db.get_single_value("Global Defaults", "default_company")
	out, missing = {}, []
	frappe.flags.estavo_onboarding = True
	try:
		customers = frappe.get_all("Unit Occupant", filters={"customer": ["is", "set"]}, pluck="customer", limit=1)
		if customers:
			out["pay link"] = "/p/" + paylink.make_token(customers[0])
		else:
			missing.append("pay link: no customer with a unit")

		try:
			subject = "Demo published announcement"
			notice = frappe.db.get_value("Estate Notice", {"company": company, "subject": subject})
			if not notice and seed:
				doc = frappe.get_doc({"doctype": "Estate Notice", "type": "Announcement", "company": company, "subject": subject,
					"detail": "A made-up announcement for the checks. Nothing is sent.", "status": "Draft"}).insert(ignore_permissions=True)
				frappe.db.set_value("Estate Notice", doc.name, "status", "Sent", update_modified=False)
				notice = doc.name
			if notice:
				# the demo notice stays on the board for every run: a notice leaves the board after its visible-until date, which made this link a time bomb (30 Dec)
				frappe.db.set_value("Estate Notice", notice, {"status": "Sent", "withdrawn_on": None, "archived_on": None, "visible_until": add_days(today(), 3)}, update_modified=False)
				recipient = frappe.db.get_value("Announcement Recipient", {"announcement": notice})
				if not recipient and seed:
					recipient = frappe.get_doc({"doctype": "Announcement Recipient", "announcement": notice, "company": company, "person_name": "Demo resident",
						"reachable": 0, "whatsapp_status": "Not sent: demo"}).insert(ignore_permissions=True).name
				if recipient:
					out["notice link"] = "/n/" + notice_links.make_token(recipient, add_days(today(), 2))
			if "notice link" not in out:
				missing.append("notice link: no published demo notice (run with seed)")
		except Exception as error:
			missing.append(f"notice link: {str(error)[:120]}")

		try:
			unit = frappe.db.get_value("Unit", {"company": company, "lettable": 1})
			if not unit and seed:
				unit = frappe.get_all("Unit", filters={"company": company}, pluck="name", order_by="name desc", limit=1)
				unit = unit[0] if unit else None
				if unit:
					frappe.db.set_value("Unit", unit, "lettable", 1)
			app = frappe.db.get_value("Renter Application", {"company": company, "invitee_name": "Demo renter (check)"})
			if not app and seed and unit:
				app = frappe.get_doc({"doctype": "Renter Application", "unit": unit, "company": company, "status": "Invited", "invitee_name": "Demo renter (check)",
					"invite_channel": "Email", "invitee_email": "demo-renter@estavo.example", "invite_hash": "x", "invite_expires": add_days(now_datetime(), 1),
					"invited_by": "Administrator", "invited_on": now_datetime()}).insert(ignore_permissions=True).name
			if app:
				token = secrets.token_urlsafe(32)
				frappe.db.set_value("Renter Application", app, {"status": "Invited", "invite_hash": hashlib.sha256(token.encode()).hexdigest(),
					"invite_expires": add_to_date(now_datetime(), days=1)}, update_modified=False)
				out["rent registration link"] = "/rent-apply/" + token
			else:
				missing.append("rent registration link: no lettable unit (run with seed)")
		except Exception as error:
			missing.append(f"rent registration link: {str(error)[:120]}")

		try:
			review = frappe.db.get_value("Rent Review", {"company": company, "reason": "Demo rent review (check)"})
			if not review and seed:
				unit = frappe.db.get_value("Unit", {"company": company, "lettable": 1})
				customers = frappe.get_all("Unit Occupant", filters={"customer": ["is", "set"]}, pluck="customer", limit=1)
				if unit and customers:
					lease = frappe.get_doc({"doctype": "Lease", "unit": unit, "company": company, "billing_customer": customers[0], "status": "Draft", "start_date": add_days(today(), 30),
						"end_date": add_days(add_months(add_days(today(), 30), 12), -1), "rent_frequency": "Monthly", "rent_amount": 100000,
						"renters": [{"customer": customers[0], "is_lead": 1}]})
					lease.flags.ignore_validate = True  # a demo draft the check link points at: this estate may not offer rentals, so the lease rules do not apply to it
					lease.insert(ignore_permissions=True)
					review = frappe.get_doc({"doctype": "Rent Review", "lease": lease.name, "company": company, "unit": unit, "status": "Notice served", "current_rent": 100000,
						"new_rent": 110000, "percent_change": 10, "effective_date": add_days(add_months(today(), 4), 30), "reason": "Demo rent review (check)", "notice_date": today(),
						"issued_by": "Administrator"}).insert(ignore_permissions=True).name
			if review:
				token = secrets.token_urlsafe(32)
				frappe.db.set_value("Rent Review", review, {"status": "Notice served", "token_hash": hashlib.sha256(token.encode()).hexdigest()}, update_modified=False)
				out["rent review link"] = "/rent-review/" + token
			else:
				missing.append("rent review link: no lettable unit with a resident (run with seed)")
		except Exception as error:
			missing.append(f"rent review link: {str(error)[:120]}")

		try:
			offer = frappe.db.get_value("Renewal Offer", {"company": company, "reason": "Demo renewal offer (check)"})
			demo_lease = frappe.db.get_value("Rent Review", {"company": company, "reason": "Demo rent review (check)"}, "lease")
			if not offer and seed and demo_lease:
				offer = frappe.get_doc({"doctype": "Renewal Offer", "lease": demo_lease, "company": company, "unit": frappe.db.get_value("Lease", demo_lease, "unit"), "status": "Offered",
					"start_date": add_days(add_months(today(), 13), 1), "end_date": add_days(add_months(today(), 25), 0), "rent_amount": 120000, "rent_frequency": "Monthly",
					"reason": "Demo renewal offer (check)", "offered_on": today(), "valid_until": add_days(today(), 30), "issued_by": "Administrator"}).insert(ignore_permissions=True).name
			if offer:
				token = secrets.token_urlsafe(32)
				frappe.db.set_value("Renewal Offer", offer, {"status": "Offered", "valid_until": add_days(today(), 30), "token_hash": hashlib.sha256(token.encode()).hexdigest()}, update_modified=False)
				out["renewal offer link"] = "/renewal-offer/" + token
			else:
				missing.append("renewal offer link: no demo lease (run with seed)")
		except Exception as error:
			missing.append(f"renewal offer link: {str(error)[:120]}")

		try:
			quit_notice = frappe.db.get_value("Quit Notice", {"company": company, "reason": "Demo quit notice (check)"})
			if not quit_notice and seed and demo_lease:
				quit_notice = frappe.get_doc({"doctype": "Quit Notice", "lease": demo_lease, "company": company, "unit": frappe.db.get_value("Lease", demo_lease, "unit"), "given_by": "Landlord",
					"status": "Served", "quit_date": add_months(today(), 7), "earliest_date": add_months(today(), 1), "period_months": 1, "period_source": "a demo", "reason": "Demo quit notice (check)",
					"served_on": today(), "served_how": "E-mail", "issued_by": "Administrator"}).insert(ignore_permissions=True).name
			if quit_notice:
				token = secrets.token_urlsafe(32)
				frappe.db.set_value("Quit Notice", quit_notice, {"status": "Served", "token_hash": hashlib.sha256(token.encode()).hexdigest()}, update_modified=False)
				out["quit notice link"] = "/quit-notice/" + token
			else:
				missing.append("quit notice link: no demo lease (run with seed)")
		except Exception as error:
			missing.append(f"quit notice link: {str(error)[:120]}")

		try:
			cert = frappe.db.get_value("Exit Certificate", {"company": company, "renter_name": "Demo renter (check)"}, ["name", "check_code"], as_dict=True)
			if not cert and seed and demo_lease:
				doc = frappe.get_doc({"doctype": "Exit Certificate", "lease": demo_lease, "company": company, "unit": frappe.db.get_value("Lease", demo_lease, "unit"), "status": "Issued",
					"renter_name": "Demo renter (check)", "unit_name": "Demo unit", "tenancy_start": add_days(today(), -400), "tenancy_end": add_days(today(), -35), "move_out_date": add_days(today(), -35),
					"check_code": secrets.token_urlsafe(9), "issued_by": "Administrator"}).insert(ignore_permissions=True)
				cert = frappe._dict(name=doc.name, check_code=doc.check_code)
			if cert:
				frappe.db.set_value("Exit Certificate", cert.name, "status", "Issued", update_modified=False)
				out["exit certificate link"] = "/exit-check/" + cert.check_code
			else:
				missing.append("exit certificate link: no demo lease (run with seed)")
		except Exception as error:
			missing.append(f"exit certificate link: {str(error)[:120]}")
	finally:
		frappe.flags.estavo_onboarding = False
	frappe.db.commit()
	return {"links": out, "missing": missing}
