"""Each staff user lands on their own workspace after login, and the Finance Office's
desk hides the modules an estate accountant never uses.

Frappe keeps the default workspace per User (not per Role), so it is set from the user's
roles: Estate Administrator / System Manager -> Kingsbay Estate, Estate Office -> Estate Office,
Finance Office -> Finance Office. A person's own different choice is never overwritten."""

import frappe

OURS = ("Kingsbay Estate", "Finance Office", "Estate Office")
# The Finance Office has no use for these; hidden from their desk only (Block Module).
# Buying is not in the list: the accountant records expenses through Purchase Invoice and Supplier (9 Dec 2026).
ACCOUNTANT_HIDDEN_MODULES = (
	"Stock", "Manufacturing", "HR", "CRM", "Projects", "Assets", "Support", "Selling",
	"Quality Management", "Maintenance", "Subcontracting", "Payroll", "Education", "Healthcare", "Agriculture", "Website", "Social", "Integrations", "Automation",
)


def workspace_for(roles) -> str | None:
	roles = set(roles)
	if {"System Manager", "Estate Administrator", "Estate President", "Auditor"} & roles:
		return "Kingsbay Estate"
	if "Estate Office" in roles:
		return "Estate Office"
	if "Finance Office" in roles:
		return "Finance Office"
	return None


def apply_to_user(doc, method=None):
	"""User on_update (and the migrate loop): set the landing workspace and, for an
	accountant-only user, hide the modules above."""
	if frappe.flags.in_install or doc.name in ("Administrator", "Guest") or doc.get("user_type") != "System User":
		return
	roles = [r.role for r in doc.get("roles") or []] if hasattr(doc, "roles") else frappe.get_roles(doc.name)
	target = workspace_for(roles)
	if not target or not frappe.db.exists("Workspace", target):
		return
	current = frappe.db.get_value("User", doc.name, "default_workspace")
	if not current or current in OURS:
		if current != target:
			frappe.db.set_value("User", doc.name, "default_workspace", target, update_modified=False)
	if target == "Finance Office" and not ({"System Manager", "Estate Administrator", "Estate President", "Estate Office"} & set(roles)):
		have = {r.module for r in frappe.get_all("Block Module", filters={"parent": doc.name, "parenttype": "User"}, fields=["module"])}
		for module in ACCOUNTANT_HIDDEN_MODULES:
			if module not in have and frappe.db.exists("Module Def", module):
				frappe.get_doc({"doctype": "Block Module", "parent": doc.name, "parenttype": "User", "parentfield": "block_modules", "module": module}).insert(ignore_permissions=True)


def apply_to_all_staff():
	"""after_migrate: existing staff get their landing page too."""
	for name in frappe.get_all("User", filters={"user_type": "System User", "enabled": 1}, pluck="name"):
		doc = frappe.get_doc("User", name)
		apply_to_user(doc)
		from estate_ops.auditor import setup as auditor

		auditor.apply_to_user(doc)


def check_app_permission():
	"""Estate Ops is on the apps screen only for estate staff (and Administrator)."""
	if frappe.session.user == "Administrator":
		return True
	return bool({"Estate Administrator", "Estate President", "Estate Office", "Finance Office", "System Manager"} & set(frappe.get_roles()))
