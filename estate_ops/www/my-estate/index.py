import frappe

from estate_ops.portal.context import get_dashboard_data, get_portal_customer, is_primary_occupant

no_cache = 1


def get_context(context):
	contact, customer = get_portal_customer()
	context.no_cache = 1
	context.update(get_dashboard_data(customer))
	context.customer_name = frappe.db.get_value("Customer", customer, "customer_name")
	context.is_primary_occupant = is_primary_occupant(contact, customer)
	context.company = _get_company(customer)
	return context


def _get_company(customer):
	company = frappe.db.get_value("Unit", {"owner": customer}, "company") or frappe.db.get_value(
		"Unit", {"occupant": customer}, "company"
	)
	return frappe.get_cached_doc("Company", company) if company else None
