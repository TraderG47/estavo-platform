from estate_ops.portal import pages
from estate_ops.utils.account_status import get_customer_account_status

no_cache = 1


def get_context(context):
	pages.resident_context(context)
	context.update(pages.home_data(context.customer, context.unit))
	context.status = get_customer_account_status(context.customer, context.unit)["status"] if context.unit else ""
	return context
