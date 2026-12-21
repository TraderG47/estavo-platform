"""The "Payment Gateway" service user.

A gateway webhook has no logged-in user (Frappe runs it as Guest) and the 10-minute jobs run as Administrator.
Neither is right for posting money: ERPNext checks the *current user's* permission on the receivable and
clearing accounts, and Administrator is break-glass only (and would flood the related-accounts report).

So the whole processing chain (record the event, post the Payment Entry, update the Gateway Transaction, restore
a suspended unit, queue the receipt) runs as this one dedicated user inside `as_gateway()`. The audit trail then
reads "Payment Gateway". The user:

* has NO password, login DISABLED (enabled = 0) and NO API key, so nobody can ever log in as it (not by password,
  not by the email login link, not by API). Frappe types it "Website User" because its role has no desk access;
* holds exactly ONE role, `Payment Gateway Service` (no desk access), with only the rights listed in RIGHTS below
  plus read/write/create on Gateway Transactions and Events (in their DocType JSON). It does not hold `Accounts User`;
* is scoped to the estate's Company with a User Permission, like every estate staff user;
* is not "staff" in the self-dealing sense, so it is never refused on a staff household's account; its actions
  on such accounts are logged as usual ("Done by Payment Gateway").
"""

from contextlib import contextmanager

import frappe

from estate_ops.utils.system_user import create_once

USER = "payment.gateway@estavo.example"  # a platform service user, the same on every site
FULL_NAME = "Payment Gateway"
ROLE = "Payment Gateway Service"
STANDARD_ROLES = ()  # none: the standard "Accounts User" role (desk access, 100+ doctypes) is no longer given
ALL_RIGHTS = ("read", "write", "create", "submit")

# doctype -> the ONLY rights of ROLE on it (Custom DocPerm rows). Everything the posting chain reads or writes, nothing else.
RIGHTS = {
	"Payment Entry": ("read", "write", "create", "submit"),  # post the receipt (no cancel, no delete, no amend)
	"Sales Invoice": ("read",),  # the invoices the payer chose
	"Customer": ("read",), "Account": ("read",), "Company": ("read",), "Cost Center": ("read",),
	"Mode of Payment": ("read",), "Fiscal Year": ("read",),
	"Unit": ("read",),
	"Estate Settings": ("read",),
}  # Gateway Transaction, Gateway Event and Gateway Status Change carry the role in their own DocType JSON


def ensure() -> str:
	"""Create the role, its permissions and the user if missing. Safe to re-run. Returns the user name."""
	_ensure_role()
	_ensure_permissions()
	_ensure_user()
	return USER


def _ensure_role():
	if not frappe.db.exists("Role", ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 0}).insert(ignore_permissions=True)
	elif frappe.db.get_value("Role", ROLE, "desk_access"):  # a role created by an earlier release had desk access on: switch it off
		frappe.db.set_value("Role", ROLE, "desk_access", 0)


def _ensure_permissions():
	from frappe.permissions import add_permission, update_permission_property

	for doctype, rights in RIGHTS.items():
		if not frappe.db.exists("DocType", doctype):
			continue
		add_permission(doctype, ROLE, 0)  # copies the standard rights across first if the doctype had none of its own
		for right in ALL_RIGHTS:
			update_permission_property(doctype, ROLE, 0, right, 1 if right in rights else 0)


def _ensure_user():
	companies = [c for c in frappe.get_all("Company", pluck="name")]
	if not frappe.db.exists("User", USER):
		user = frappe.get_doc(
			{
				"doctype": "User", "email": USER, "first_name": FULL_NAME, "user_type": "Website User", "enabled": 0,
				"send_welcome_email": 0, "new_password": None, "roles": [],
			}
		)
		user.flags.ignore_permissions = True
		user.flags.no_welcome_mail = True
		user.insert()
	user = frappe.get_doc("User", USER)
	wanted = {ROLE, *STANDARD_ROLES}
	have = {r.role for r in user.roles}
	changed = False
	for role in sorted(wanted - have):
		user.append("roles", {"role": role})
		changed = True
	for row in [r for r in user.roles if r.role not in wanted]:  # e.g. the old "Accounts User": this user holds exactly one role
		user.remove(row)
		changed = True
	if user.enabled:
		user.enabled = 0
		changed = True
	if changed:
		user.flags.ignore_permissions = True
		user.save()
	# never a key: remove one if somebody generated it
	if frappe.db.get_value("User", USER, "api_key"):
		frappe.db.set_value("User", USER, {"api_key": None})
	for company in companies:
		if not frappe.db.exists("User Permission", {"user": USER, "allow": "Company", "for_value": company}):
			frappe.get_doc({"doctype": "User Permission", "user": USER, "allow": "Company", "for_value": company}).insert(ignore_permissions=True)


@contextmanager
def as_gateway():
	"""Run the block as the Payment Gateway user and put the previous user back, whatever happens."""
	create_once(USER, ensure)
	previous = frappe.session.user
	frappe.set_user(USER)
	try:
		yield
	finally:
		frappe.set_user(previous)
