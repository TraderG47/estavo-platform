import frappe

from estate_ops.access import guard_keys


def execute(filters=None):
	"""Who is on duty, unused keys and keys left today (§3.6)."""
	columns = [
		{"fieldname": "guard", "label": "Guard", "fieldtype": "Link", "options": "Gate Guard", "width": 110},
		{"fieldname": "full_name", "label": "Name", "fieldtype": "Data", "width": 180},
		{"fieldname": "on_duty_until", "label": "On duty until", "fieldtype": "Datetime", "width": 170},
		{"fieldname": "gate", "label": "Gate", "fieldtype": "Data", "width": 130},
		{"fieldname": "key_valid_until", "label": "Unused key valid until", "fieldtype": "Datetime", "width": 170},
		{"fieldname": "keys_left", "label": "Keys left today", "fieldtype": "Int", "width": 120},
	]
	company = frappe.db.get_value("User", frappe.session.user, "estate_company")
	wanted = {"status": "Active", **({"company": company} if company else {})}
	rows = []
	for g in frappe.get_all("Gate Guard", filters=wanted, fields=["name", "full_name"], order_by="full_name"):
		session, key = guard_keys.active_session(g.name), guard_keys.unused_key(g.name)
		rows.append({
			"guard": g.name, "full_name": g.full_name, "on_duty_until": session and session.ends_on, "gate": session and session.gate,
			"key_valid_until": key and key.expires_on, "keys_left": max(0, guard_keys.DAILY_LIMIT - guard_keys.keys_today(g.name)),
		})
	rows.sort(key=lambda r: (not r["on_duty_until"], not r["key_valid_until"], r["full_name"]))
	return columns, rows
