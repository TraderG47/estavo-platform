from estate_ops.portal import pages

no_cache = 1


def get_context(context):
	pages.resident_context(context)
	context.members = pages.household_data(context.unit)
	return context
