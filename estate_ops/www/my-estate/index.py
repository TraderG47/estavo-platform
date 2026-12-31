import frappe
from frappe.utils import today

from estate_ops import services

from estate_ops.billing import credit as credit_mod
from estate_ops.portal import pages
from estate_ops.portal.context import get_dashboard_data
from estate_ops.portal.credit_view import credit_line

no_cache = 1


def get_context(context):
	pages.resident_context(context)
	context.update(get_dashboard_data(context.customer))
	context.credit_text = credit_line(context.customer)
	company = context.company.name if context.company else None
	context.service_access_codes = services.service_enabled(company, "access_codes")
	if context.service_access_codes:
		context.update(pages.codes_data(context.unit, context.contact, context.customer))
	else:
		context.active_codes = []
	context.invoices, context.payments, context.issues = context.invoices[:5], context.payments[:5], context.issues[:5]
	from estate_ops.whatsapp.notify import recent_notices

	context.notices = recent_notices(context.company.name if context.company else None)
	context.active_codes = context.active_codes[:5]
	from estate_ops.portal import moveout

	context.move_out = moveout.household_notice(context.customer) if services.service_enabled(company, "move_out") else None
	context.rental_links = rental_links()
	context.internet_notice = internet_notice(company, context.unit)
	return context


def internet_notice(company, unit):
	"""What NETAVO has confirmed about this household's internet, in plain words (spec netavo section 6), or None. A failure here never breaks the home page."""
	try:
		from estate_ops.netavo import notices, service

		return notices.resident_notice(unit) if unit and service.enabled(company) else None
	except Exception:
		return None


def rental_links() -> list:
	"""Links to the rental pages that apply to this person: the tenancy of a renter, the statement of an owner of a rented building. A failure here never breaks the home page."""
	try:
		from estate_ops.rentals import owners, statements

		mine = statements.my_customers()
		links = []
		if mine and frappe.db.exists("Lease Renter", {"customer": ["in", list(mine)], "parenttype": "Lease"}):
			links.append(("/my-estate/tenancy", "My tenancy"))
		if mine and any(statements.buildings_of(c, today(), today()) for c in mine) and any(owners.enabled(frappe.db.get_value("Building", b, "company")) for c in mine for b in statements.buildings_of(c, today(), today())):
			links.append(("/my-estate/owner-statement", "Owner statement"))
		return links
	except Exception:
		return []
