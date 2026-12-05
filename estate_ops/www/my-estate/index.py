import frappe

from estate_ops.billing import credit as credit_mod
from estate_ops.portal import pages
from estate_ops.portal.context import get_dashboard_data
from estate_ops.portal.credit_view import credit_line

no_cache = 1


def get_context(context):
	pages.resident_context(context)
	context.update(get_dashboard_data(context.customer))
	context.credit_text = credit_line(context.customer)
	context.update(pages.codes_data(context.unit, context.contact, context.customer))
	context.invoices, context.payments, context.issues = context.invoices[:5], context.payments[:5], context.issues[:5]
	from estate_ops.whatsapp.notify import recent_notices

	context.notices = recent_notices(context.company.name if context.company else None)
	context.active_codes = context.active_codes[:5]
	from estate_ops.portal import moveout

	context.move_out = moveout.household_notice(context.customer)
	return context
