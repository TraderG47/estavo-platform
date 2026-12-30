import frappe
from frappe.utils import add_months, get_first_day, get_last_day, today

from estate_ops.rentals import statements

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.redirect("/login?redirect-to=/my-estate/owner-statement")
	context.no_cache = 1
	context.show_sidebar = 0
	start = frappe.form_dict.get("start") or str(get_first_day(add_months(today(), -1)))
	end = frappe.form_dict.get("end") or str(get_last_day(add_months(today(), -1)))
	context.start, context.end = start, end
	context.statements = []
	context.error = ""
	try:
		for owner in sorted(statements.my_customers()):
			data = statements.statement(owner, start, end)
			if data["buildings"]:
				context.statements.append(data)
	except Exception as e:  # a bad date typed into the page: say so plainly
		context.error = frappe.utils.strip_html(str(e))[:200]
	return context
