"""Shared builders for tests that need a Company + Unit + occupants."""

import secrets

import frappe
from frappe.utils import add_days, today

def make_company(name="Test Estate Co 2"):
	# Company.create_default_warehouses() hardcodes a Warehouse Type "Transit"
	# link; Items need an Item Group and UOM; none are seeded outside the
	# Setup Wizard, which tests bypass.
	if not frappe.db.exists("Warehouse Type", "Transit"):
		frappe.get_doc({"doctype": "Warehouse Type", "name": "Transit"}).insert(ignore_permissions=True)
	if not frappe.db.exists("Item Group", "All Item Groups"):
		frappe.get_doc({"doctype": "Item Group", "item_group_name": "All Item Groups", "is_group": 1}).insert(ignore_permissions=True)
	if not frappe.db.exists("UOM", "Nos"):
		frappe.get_doc({"doctype": "UOM", "uom_name": "Nos"}).insert(ignore_permissions=True)
	for year in ("2025", "2026", "2027"):
		if not frappe.db.exists("Fiscal Year", year) and not frappe.db.exists(
			"Fiscal Year",
			{"year_start_date": ["<=", f"{year}-01-01"], "year_end_date": [">=", f"{year}-12-31"]},
		):
			frappe.get_doc(
				{"doctype": "Fiscal Year", "year": year, "year_start_date": f"{year}-01-01", "year_end_date": f"{year}-12-31"}
			).insert(ignore_permissions=True)
	if not frappe.db.exists("Price List", "Standard Selling"):
		frappe.get_doc(
			{"doctype": "Price List", "price_list_name": "Standard Selling", "currency": "NGN", "selling": 1}
		).insert(ignore_permissions=True)
	for priority in ("Low", "Medium", "High", "Urgent"):
		if not frappe.db.exists("Issue Priority", priority):
			frappe.get_doc({"doctype": "Issue Priority", "name": priority}).insert(ignore_permissions=True)
	if frappe.db.exists("Company", name):
		return name
	return frappe.get_doc(
		{"doctype": "Company", "company_name": name, "default_currency": "NGN", "country": "Nigeria"}
	).insert(ignore_permissions=True).name


def unique_phone():
	"""A fresh, valid-looking local Nigerian mobile number (11 digits)."""
	return f"080{secrets.randbelow(10**8):08d}"


def make_customer(name="Access Test Household"):
	return frappe.get_doc({"doctype": "Customer", "customer_name": name, "customer_type": "Individual"}).insert(
		ignore_permissions=True
	)


def retire_leftover_contacts(phone):
	"""Tests that use a fixed phone number run on a site where earlier (committed) runs may
	have left a Contact with that number. The one-active-Contact-per-number guard
	(whatsapp/contacts.py) would refuse a second one, so flag the leftover as Former
	(inside the test's own transaction, so the rollback restores it)."""
	from estate_ops.whatsapp.contacts import active_contact_for_phone

	while (leftover := active_contact_for_phone(phone)):
		frappe.db.set_value("Contact", leftover, "estate_resident_status", "Former Resident")


def make_contact(first_name, phone=None):
	if phone:
		retire_leftover_contacts(phone)
	contact = frappe.get_doc(
		{
			"doctype": "Contact",
			"first_name": first_name,
			"phone_nos": [{"phone": phone or unique_phone(), "is_primary_mobile_no": 1}],
		}
	)
	contact.insert(ignore_permissions=True)
	return contact


def make_unit(company):
	building = frappe.get_doc(
		{"doctype": "Building", "building_name": f"Test Building {secrets.token_hex(4)}", "company": company}
	).insert(ignore_permissions=True)
	return frappe.get_doc(
		{"doctype": "Unit", "unit_name": f"Test Unit {secrets.token_hex(4)}", "company": company, "building": building.name}
	).insert(ignore_permissions=True)


def add_occupant(unit, contact, customer, **overrides):
	row = {
		"contact": contact.name,
		"customer": customer.name,
		"role": "Household",
		"active_from": add_days(today(), -30),
		"whatsapp_verified": 1,
	}
	row.update(overrides)
	unit.append("occupants", row)
	unit.save(ignore_permissions=True)
	return unit


def set_estate_setting(testcase, company, **values):
	"""Set Estate Settings fields for a test and put them back afterwards. Code under
	test commits, so a plain insert/rollback would leak the row (and its values) into
	every later test on this site."""
	if frappe.db.exists("Estate Settings", company):
		old = frappe.db.get_value("Estate Settings", company, list(values), as_dict=True)
		frappe.db.set_value("Estate Settings", company, values)

		def restore():
			frappe.db.set_value("Estate Settings", company, dict(old))
			frappe.db.commit()
	else:
		frappe.get_doc({"doctype": "Estate Settings", "company": company, **values}).insert(ignore_permissions=True)

		def restore():
			frappe.db.delete("Estate Settings", {"name": company})
			frappe.db.commit()

	testcase.addCleanup(restore)
