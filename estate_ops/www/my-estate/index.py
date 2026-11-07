import frappe

from estate_ops.portal.context import get_dashboard_data, get_portal_customer, is_primary_occupant

no_cache = 1


def get_context(context):
	contact, customer = get_portal_customer()
	context.no_cache = 1
	context.update(get_dashboard_data(customer))
	context.customer_name = frappe.db.get_value("Customer", customer, "customer_name")
	context.is_primary_occupant = is_primary_occupant(contact, customer)
	context.company, context.estate_settings = _get_company_and_settings(customer)
	from estate_ops.whatsapp.notify import recent_notices

	context.notices = recent_notices(context.company.name if context.company else None)
	return context


def _get_company_and_settings(customer):
	company_name = frappe.db.get_value(
		"Unit", {"owner_customer": customer}, "company"
	) or frappe.db.get_value("Unit", {"occupant": customer}, "company")
	if not company_name:
		return None, None
	company = frappe.get_cached_doc("Company", company_name)
	settings = (
		frappe.get_cached_doc("Estate Settings", company_name)
		if frappe.db.exists("Estate Settings", company_name)
		else None
	)
	return company, settings
