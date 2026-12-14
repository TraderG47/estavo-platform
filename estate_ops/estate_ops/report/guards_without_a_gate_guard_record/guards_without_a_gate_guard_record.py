import frappe

from estate_ops.access import guard_keys


def execute(filters=None):
	"""Enabled Security-Gate-only accounts with no Gate Guard: to be registered before key login is switched on."""
	columns = [
		{"fieldname": "user", "label": "User", "fieldtype": "Link", "options": "User", "width": 260},
		{"fieldname": "full_name", "label": "Name", "fieldtype": "Data", "width": 180},
		{"fieldname": "mobile", "label": "Number", "fieldtype": "Data", "width": 150},
		{"fieldname": "note", "label": "Check", "fieldtype": "Data", "width": 420},
	]
	company = frappe.db.get_value("User", frappe.session.user, "estate_company")
	rows = []
	users = frappe.db.sql(
		"""select distinct u.name, u.full_name, u.mobile_no, u.phone, u.estate_company from `tabUser` u
		join `tabHas Role` r on r.parent = u.name and r.parenttype = 'User' and r.role = 'Security Gate'
		where u.enabled = 1 order by u.full_name""",
		as_dict=True,
	)
	for u in users:
		if not guard_keys.guard_only(u.name) or guard_keys.guard_of_user(u.name):
			continue
		if company and u.estate_company and u.estate_company != company:
			continue
		number = u.mobile_no or u.phone
		if not number:
			note = "No number to check"
		elif guard_keys.number_is_resident(number):
			note = "Belongs to a resident or landlord: register with a different number"
		else:
			note = ""
		rows.append({"user": u.name, "full_name": u.full_name, "mobile": number or "", "note": note})
	return columns, rows
