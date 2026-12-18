"""Which gate a check-in is recorded at (spec §4, rule 5).

The guard page offers only active gates of the guard's estate. The server never trusts what the
page sends: a gate name is accepted only if it is an active Gate of the guard's Company. Otherwise
the guard's own ``default_gate``, then the estate's ``default_gate`` (Estate Settings), is used.
Only if both are empty is the gate stored blank (the notice then says "at the estate gate").
A wrong or missing gate never blocks a check-in; any fallback is recorded on the use row.
"""

import frappe

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

UNKNOWN_GATE_WORDING = "the estate gate"


def guard_company(user: str, fallback: str | None = None) -> str | None:
	"""The guard's Company (User.estate_company); staff using the page without one fall back to
	the Company of the code being checked in."""
	mine = frappe.db.get_value("User", user, "estate_company") if user else None
	if mine or fallback:
		return mine or fallback
	companies = frappe.get_all("Estate Settings", pluck="name", limit=2)  # one Company per estate
	return companies[0] if len(companies) == 1 else None


def is_valid_gate(name: str | None, company: str | None) -> bool:
	if not name or not company:
		return False
	return bool(frappe.db.exists("Gate", {"name": name, "company": company, "active": 1}))


def guard_default(user: str, company: str | None) -> str:
	name = None
	if user:
		name = (frappe.db.get_value("Gate Guard", {"user": user, "status": "Active"}, "default_gate")
			or frappe.db.get_value("User", user, "default_gate"))
	return name if is_valid_gate(name, company) else ""


def estate_default(company: str | None) -> str:
	name = company and get_setting(company, "default_gate")
	return name if is_valid_gate(name, company) else ""


def active_gates(company: str | None) -> list[dict]:
	if not company:
		return []
	return frappe.get_all(
		"Gate", filters={"company": company, "active": 1}, fields=["name", "gate_type"], order_by="gate_type asc, name asc"
	)


def options_for(user: str, company: str | None) -> dict:
	"""What the /gate picker shows: only active gates, plus the defaults it preselects from."""
	return {
		"company": company,
		"gates": [{"name": g.name, "type": g.gate_type} for g in active_gates(company)],
		"guard_default": guard_default(user, company),
		"estate_default": estate_default(company),
	}


def resolve(user: str, company: str | None, requested: str | None) -> dict:
	"""-> {"gate": name or "", "requested": what was sent, "fallback": note or ""}."""
	requested = (requested or "").strip()[:140]
	if is_valid_gate(requested, company):
		return {"gate": requested, "requested": requested, "fallback": ""}
	why = "No gate was chosen" if not requested else f"\"{requested}\" is not an active gate of this estate"
	mine = guard_default(user, company)
	if mine:
		return {"gate": mine, "requested": requested, "fallback": f"{why}; used the guard's default gate ({mine})"}
	estate = estate_default(company)
	if estate:
		return {"gate": estate, "requested": requested, "fallback": f"{why}; used the estate's default gate ({estate})"}
	return {"gate": "", "requested": requested, "fallback": f"{why}, and no default gate is set; gate left blank"}


# The role staff are named with when they clear someone in (§2.1): the first of these they hold.
STAFF_LABEL_ROLES = ("Estate President", "Estate Administrator", "Estate Office", "System Manager")


def guard_label(user: str | None) -> str:
	"""A guard: "Musa A." (the Gate Guard's name). Staff: "Ada O. (Estate Administrator)"."""
	from estate_ops.access import guard_keys

	if not user:
		return "the gate officer"
	registered = frappe.db.get_value("Gate Guard", {"user": user}, "full_name")
	if registered:
		return guard_keys.label(registered)
	first, last, full = frappe.db.get_value("User", user, ["first_name", "last_name", "full_name"]) or (None, None, None)
	first = (first or full or user.split("@")[0]).strip()
	last = (last or "").strip()
	name = f"{first} {last[0].upper()}." if last else first
	role = None
	if user != "Administrator":
		roles = set(frappe.get_roles(user))
		role = next((r for r in STAFF_LABEL_ROLES if r in roles), None)
	return f"{name} ({role})" if role else name
