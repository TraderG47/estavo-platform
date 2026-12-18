"""The gate on hold (spec 9.2): manual verification. Codes are not validated; each entry is logged as manual."""

import frappe
from frappe.utils import cint, now_datetime

from estate_ops.access import gates, guard_keys
from estate_ops.access.gate import GATE_ROLES
from estate_ops.licensing import enforce


@frappe.whitelist(methods=["POST"])
def manual_entry(visitor: str, unit: str, headcount: int = 1, gate: str = "", code_quoted: str = "",
                 confirmed_with: str = "", note: str = "") -> dict:
	if frappe.session.user == "Guest" or not GATE_ROLES & set(frappe.get_roles()):
		frappe.throw("Not permitted", frappe.PermissionError)
	if not enforce.gate_manual():
		frappe.throw("Manual verification is only used while the service is on hold. Check the visitor's code.")
	visitor, unit = (visitor or "").strip(), (unit or "").strip()
	if not visitor or not unit:
		frappe.throw("Enter the visitor and the unit.")
	headcount = cint(headcount)
	if not 1 <= headcount <= 50:
		frappe.throw("Headcount must be between 1 and 50.")
	company = gates.guard_company(frappe.session.user)
	if not company:
		companies = frappe.get_all("Estate Settings", pluck="name")
		company = companies[0] if len(companies) == 1 else None
	doc = frappe.get_doc({
		"doctype": "Manual Gate Entry", "entered_on": now_datetime(), "company": company, "gate": (gate or "")[:140],
		"visitor": visitor[:140], "unit": unit[:140], "headcount": headcount, "code_quoted": (code_quoted or "")[:20],
		"confirmed_with": (confirmed_with or "")[:140], "guard": frappe.session.user,
		"gate_session": guard_keys.current_session_name(), "note": (note or "")[:500],
	}).insert(ignore_permissions=True)
	return {"ok": True, "name": doc.name, "entered_at": frappe.utils.format_datetime(doc.entered_on, "d MMM yyyy, h:mm a")}
