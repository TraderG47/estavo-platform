"""No tenant user can run code: server scripts are off, and nobody on an estate can create a Server Script, a Python custom script or use the System Console
(console v2, defence in depth: the shared backend must not be a place where a client can execute anything)."""
import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import hooks, roles, script_lockdown
from estate_ops.utils.role_users import make_user

CODE_DOCTYPES = ("Server Script", "System Console", "Client Script", "Custom HTML Block")
MAY_WRITE_CODE = {"Administrator", "System Manager", "Script Manager", "Workspace Manager"}  # platform roles, never given on an estate (roles.NEVER_ASSIGNED_ON_ESTATE and the platform-only rule)


class TestNoCodeOnATenantSite(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		script_lockdown.apply()  # what every migrate does (the hook below); the test site may predate it
		frappe.db.commit()

	def test_it_is_applied_after_every_migrate(self):
		self.assertIn("estate_ops.script_lockdown.apply", hooks.after_migrate)

	def test_server_scripts_are_off(self):
		self.assertFalse(frappe.conf.get("server_script_enabled"), "server_script_enabled must not be set on a tenant site")
		self.assertFalse(frappe.get_site_config().get("server_script_enabled"))

	def test_only_platform_roles_can_create_or_change_a_script(self):
		for doctype in CODE_DOCTYPES:
			if not frappe.db.exists("DocType", doctype):
				continue
			# Frappe uses a doctype's Custom DocPerm rows INSTEAD of its own DocPerm rows once any exist
			table = "Custom DocPerm" if frappe.db.exists("Custom DocPerm", {"parent": doctype}) else "DocPerm"
			granted = set(frappe.get_all(table, filters={"parent": doctype}, or_filters={"create": 1, "write": 1, "delete": 1, "import": 1}, pluck="role"))
			with self.subTest(doctype=doctype):
				self.assertFalse(granted - MAY_WRITE_CODE, f"{doctype}: roles that can create or change it: {sorted(granted - MAY_WRITE_CODE)}")

	def test_no_client_role_can_use_the_system_console(self):
		table = "Custom DocPerm" if frappe.db.exists("Custom DocPerm", {"parent": "System Console"}) else "DocPerm"
		perms = set(frappe.get_all(table, filters={"parent": "System Console"}, pluck="role"))
		self.assertFalse(perms & set(roles.ESTATE_ROLES))
		self.assertFalse(perms - {"Administrator", "System Manager"})

	def test_no_client_role_is_a_platform_role_and_none_can_be_given_one(self):
		self.assertFalse(set(roles.ESTATE_ROLES) & (MAY_WRITE_CODE | {roles.MASTER}))
		for role in roles.ESTATE_ROLES:
			actor = make_user(role)
			for platform in ("System Manager", "Script Manager", "Workspace Manager", roles.MASTER):
				with self.subTest(actor_role=role, assign=platform):
					self.assertFalse(roles.may_assign(platform, actor))

	def test_a_staff_user_cannot_put_a_script_on_a_workspace(self):
		for role in roles.DESK_ROLES:
			user = make_user(role)
			for ptype in ("create", "write", "delete"):
				with self.subTest(role=role, ptype=ptype):
					self.assertFalse(frappe.has_permission("Custom HTML Block", ptype, user=user))

	def test_a_client_role_user_has_no_permission_on_the_code_doctypes(self):
		for role in roles.ESTATE_ROLES:
			user = make_user(role)
			for doctype in ("Server Script", "System Console", "Client Script"):
				if not frappe.db.exists("DocType", doctype):
					continue
				for ptype in ("create", "write", "delete"):
					with self.subTest(role=role, doctype=doctype, ptype=ptype):
						self.assertFalse(frappe.has_permission(doctype, ptype, user=user))
