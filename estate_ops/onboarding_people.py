"""Onboarding by ESTAVO Master (spec section 10): the first Estate President and Estate Administrator of an estate.
Called through `ops/tenant.py create-estate-president | create-estate-admin` (bench execute), never from desk."""

import json

import frappe
from frappe.utils import validate_email_address

from estate_ops import master, roles


def create(role: str, email: str, full_name: str, company: str | None = None, additional: int = 0, reset_link: int = 0) -> dict:
	"""With reset_link, no e-mail is sent: the answer carries a one-time password-reset link for the person instead
	(no password is ever set or shown)."""
	if role not in (roles.PRESIDENT, roles.ADMIN):
		frappe.throw(f"Only {roles.PRESIDENT} and {roles.ADMIN} are created at onboarding")
	email = (email or "").strip().lower()
	if not validate_email_address(email) or email.endswith(".invalid"):
		frappe.throw("A real e-mail address is needed: the password is set from an e-mailed link")
	holders = [u for u in roles.users_with((role,)) if u != master.MASTER_USER]
	if holders and not int(additional):
		return {"created": False, "user": holders[0], "note": f"{role} already exists (pass --additional for another)"}
	company = company or (frappe.get_all("Company", pluck="name") or [None])[0]
	if frappe.db.exists("User", email):
		frappe.throw(f"{email} already has an account on this estate")
	first, _, last = (full_name or email).partition(" ")
	user = frappe.get_doc({"doctype": "User", "email": email, "first_name": first, "last_name": last,
	                       "user_type": "System User", "send_welcome_email": 0 if int(reset_link) else 1, "role_profile_name": role})
	user.append("role_profiles", {"role_profile": role})
	if company and user.meta.has_field("estate_company"):
		user.estate_company = company
	user.flags.ignore_permissions = True
	user.insert()
	if company and not frappe.db.exists("User Permission", {"user": email, "allow": "Company", "for_value": company}):
		# (setting estate_company may already have made it)
		frappe.get_doc({"doctype": "User Permission", "user": email, "allow": "Company", "for_value": company,
		                "apply_to_all_doctypes": 1}).insert(ignore_permissions=True)
	master.log_action(f"Create {role}", target=email, reason="onboarding" + (" (reset link handed to the Master)" if int(reset_link) else ""))
	out = {"created": True, "user": email, "roles": sorted(r.role for r in frappe.get_doc("User", email).roles)}
	if int(reset_link):
		out["reset_link"] = frappe.get_doc("User", email)._reset_password(send_email=False)  # v16: the link, no e-mail
	frappe.db.commit()
	return out


def reset_link(email: str) -> dict:
	"""A one-time password-reset link for an existing estate staff account, for the Master to hand over (no e-mail, no
	password set or shown). Never for Administrator, the Master user or a System Manager: those never sign in with a
	password on a tenant domain (spec section 10)."""
	email = (email or "").strip().lower()
	if not frappe.db.exists("User", email):
		frappe.throw(f"{email} has no account on this site")
	user = frappe.get_doc("User", email)
	if email in ("administrator", master.MASTER_USER) or "System Manager" in {r.role for r in user.roles} or not user.enabled:
		frappe.throw("No reset link for this account")
	link = user._reset_password(send_email=False)
	master.log_action("Reset link issued", target=email, reason="handed to the user by ESTAVO Master")
	frappe.db.commit()
	return {"user": email, "reset_link": link}


def reset_link_json(**kw):
	print(json.dumps(reset_link(**kw)))


def create_json(**kw):
	"""For ops/tenant.py: one JSON line on stdout."""
	print(json.dumps(create(**kw)))
