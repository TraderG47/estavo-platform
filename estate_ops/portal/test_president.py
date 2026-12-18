"""The Estate President, tested as real users built from the Role Profiles the people are given: everything an Estate
Manager can do plus the extras, and the staff access actions with everything they must refuse."""

import pathlib
import re
from unittest.mock import patch

import frappe
from frappe.permissions import get_role_permissions
from frappe.tests import IntegrationTestCase

from estate_ops.access.deputy import change_primary_resident
from estate_ops.portal import self_dealing, staff_access, workspaces
from estate_ops.portal.context import get_portal_customer
from estate_ops.portal.landing import get_home_page
from estate_ops.portal.website_users import ensure_website_user
from estate_ops.utils.estate_test_fixtures import add_occupant, make_company, make_contact, make_customer, make_unit, unique_phone
from estate_ops.utils.role_users import as_user

PRESIDENT, MANAGER = "Estate President", "Estate Administrator"
RIGHTS = ("select", "read", "write", "create", "delete", "submit", "cancel", "amend", "print", "email", "report", "import", "export", "share")
COMPANY = "President Test Estate"


class Base(IntegrationTestCase):
	"""Nothing is committed and no mail leaves: every user made here disappears with the rollback."""

	def setUp(self):
		for target in (patch.object(frappe.db, "commit"), patch("frappe.sendmail")):
			mock = target.start()
			self.addCleanup(target.stop)
		self.mail = mock
		self.company = make_company(COMPANY)
		self.company = getattr(self.company, "name", self.company) or COMPANY
		self.president = self.person(profile=PRESIDENT)
		self.manager = self.person(profile=MANAGER)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def person(self, profile=None, roles=(), company=None, user_type="System User"):
		values = {
			"doctype": "User", "email": f"pr.{frappe.generate_hash(length=8)}@president-test.example", "first_name": "President Test",
			"send_welcome_email": 0, "user_type": user_type, "estate_company": company or self.company,
			"roles": [{"role": r} for r in roles],
		}
		if profile:
			values["role_profiles"] = [{"role_profile": profile}]
		doc = frappe.get_doc(values)
		doc.flags.ignore_permissions = True
		return doc.insert().name

	def roles(self, user):
		return set(frappe.get_all("Has Role", filters={"parent": user, "parenttype": "User"}, pluck="role"))


class TestPresidentIsASupersetOfTheManager(Base):
	def test_one_profile_is_all_a_president_needs(self):
		self.assertEqual(self.roles(self.president) - {"All", "Guest", "Desk User"}, (self.roles(self.manager) - {MANAGER, "All", "Guest", "Desk User"}) | {PRESIDENT})

	def test_every_right_on_every_doctype_the_manager_has_the_president_has(self):
		missing = []
		for doctype in frappe.get_all("DocType", filters={"istable": 0}, pluck="name"):
			meta = frappe.get_meta(doctype)
			theirs = get_role_permissions(meta, user=self.manager)
			ours = get_role_permissions(meta, user=self.president)
			missing += [f"{doctype}:{r}" for r in RIGHTS if theirs.get(r) and not ours.get(r)]
			for kind in ("read", "write"):
				lost = set(meta.get_permlevel_access(kind, user=self.manager)) - set(meta.get_permlevel_access(kind, user=self.president))
				missing += [f"{doctype}:{kind} level {level}" for level in sorted(lost)]
		self.assertEqual(missing, [])

	def test_every_report_page_and_workspace_the_manager_opens_the_president_opens(self):
		def reports():
			return {n for n in frappe.get_all("Report", filters={"disabled": 0}, pluck="name") if frappe.get_doc("Report", n).is_permitted()}

		def pages():
			return {n for n in frappe.get_all("Page", pluck="name") if frappe.get_doc("Page", n).is_permitted()}

		def desks():
			from frappe.desk.desktop import get_workspaces

			return {p["name"] for p in get_workspaces()["pages"]}

		for kind in (reports, pages, desks):
			frappe.local.request_cache.clear()  # Frappe keeps the workspace list for the length of a request
			with as_user(self.manager):
				theirs = kind()
			frappe.local.request_cache.clear()
			with as_user(self.president):
				ours = kind()
			with self.subTest(kind=kind.__name__):
				self.assertEqual(theirs - ours, set())
		frappe.local.request_cache.clear()
		with as_user(self.president):
			self.assertTrue(frappe.get_doc("Report", "Population Report").is_permitted())
			self.assertTrue({"Estate Office", "Kingsbay Estate"} <= desks())
			self.assertTrue(frappe.get_doc("Page", "staff-access").is_permitted())
		with as_user(self.manager):
			self.assertTrue(frappe.get_doc("Report", "Population Report").is_permitted())
			self.assertFalse(frappe.get_doc("Page", "staff-access").is_permitted())

	def test_the_president_submits_payments_and_invoices_and_both_import_the_estate_register(self):
		with as_user(self.president):
			for doctype in ("Payment Entry", "Sales Invoice"):
				self.assertTrue(frappe.has_permission(doctype, "submit"), doctype)
		for user in (self.president, self.manager):
			with as_user(user):
				for doctype in ("Building", "Unit", "Block"):
					self.assertTrue(frappe.has_permission(doctype, "import"), (user, doctype))

	def test_the_president_gets_no_write_on_users_or_roles(self):
		with as_user(self.president):
			for right in ("write", "create", "delete"):
				self.assertFalse(frappe.has_permission("Role", right), right)
			for right in ("create", "delete"):
				self.assertFalse(frappe.has_permission("User", right), right)
			self.assertFalse(frappe.has_permission("User", "write", doc=self.manager))
			# their own record is shared with them (profile editing): roles still cannot be added through it
			me = frappe.get_doc("User", self.president)
			me.append("roles", {"role": "System Manager"})
			me.save()
		self.assertNotIn("System Manager", self.roles(self.president))

	def test_the_president_lands_on_the_estate_desk(self):
		self.assertEqual(get_home_page(self.president), "/desk")
		self.assertEqual(workspaces.workspace_for(self.roles(self.president)), "Kingsbay Estate")

	def test_no_role_check_names_the_manager_without_the_president(self):
		root = pathlib.Path(frappe.get_app_path("estate_ops"))
		check = re.compile(r"""[\{\(\[][^\{\(\[\n]*["']Estate Administrator["']|role\s*=\s*'Estate Administrator'|has_role\(["']Estate Administrator""")
		missed = []
		for path in [*root.rglob("*.py"), *root.rglob("*.js")]:
			name = path.relative_to(root).as_posix()
			if path.name.startswith("test_") or "test_data" in name or name.startswith("patches/") or name in ("hooks.py", "portal/staff_access.py"):
				continue
			for number, line in enumerate(path.read_text().splitlines(), 1):
				if check.search(line) and PRESIDENT not in line and "refusal_message" not in line:
					missed.append(f"{name}:{number}: {line.strip()}")
		self.assertEqual(missed, [])


class TestPresidentInAHousehold(Base):
	def setUp(self):
		super().setUp()
		self.unit = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		self.customer = make_customer(f"President House {frappe.generate_hash(length=5)}")
		self.primary = make_contact("Head", unique_phone())
		self.member = make_contact("Second", unique_phone())
		add_occupant(self.unit, self.primary, self.customer, role="Primary Resident", is_primary=1, whatsapp_verified=1)
		add_occupant(self.unit, self.member, self.customer, role="Household", whatsapp_verified=1)

	def row(self, contact):
		return frappe.db.get_value("Unit Occupant", {"parent": self.unit.name, "contact": contact.name}, "name")

	def test_the_president_changes_the_primary_resident_and_grants_special_codes(self):
		with as_user(self.president), patch("estate_ops.whatsapp.notify._enqueue"):
			change_primary_resident(self.unit.name, self.row(self.member), "family decision")
			unit = frappe.get_doc("Unit", self.unit.name)
			next(r for r in unit.occupants if r.contact == self.primary.name).can_generate_special_codes = 1
			unit.save()
		self.assertEqual(frappe.db.get_value("Unit Occupant", self.row(self.member), "role"), "Primary Resident")

	def test_the_own_household_guard_applies_to_the_president_too(self):
		frappe.db.set_value("Contact", self.member.name, "staff_user", self.president)
		with as_user(self.president), self.assertRaises(frappe.PermissionError):
			self_dealing.check("Test action", [self.customer.name])

	def test_a_verified_primary_resident_opens_my_estate_and_sees_only_their_own(self):
		other = make_customer(f"Other House {frappe.generate_hash(length=5)}")
		other_unit = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		add_occupant(other_unit, make_contact("Neighbour", unique_phone()), other, role="Primary Resident", is_primary=1)
		user = ensure_website_user(self.primary.name, self.customer.name)
		with as_user(user):
			self.assertEqual(get_portal_customer(), (self.primary.name, self.customer.name))
			for doctype, name in (("Unit", self.unit.name), ("Unit", other_unit.name), ("Customer", other.name)):
				self.assertFalse(frappe.has_permission(doctype, "read", doc=name), (doctype, name))
		self.assertEqual(get_home_page(user), "/my-estate")


class TestStaffAccess(Base):
	def logs(self, user):
		return frappe.get_all("Staff Access Log", filters={"staff_user": user}, fields=["acted_by", "action", "roles_changed", "disabled", "reason"], order_by="creation asc")

	def test_revoking_a_managers_access(self):
		self.person(roles=["System Manager"])  # somebody to email
		with as_user(self.president):
			self.assertIn(self.manager, [r["user"] for r in staff_access.list_staff()["staff"]])
			staff_access.revoke_access(self.manager, "left the estate office")
		self.assertEqual(frappe.db.get_value("User", self.manager, "enabled"), 0)
		self.assertFalse(self.roles(self.manager) & {MANAGER, "Accounts Manager", "Sales Manager", "Support Team"})
		[log] = self.logs(self.manager)
		self.assertEqual((log.acted_by, log.action, log.disabled, log.reason), (self.president, "Revoke access", 1, "left the estate office"))
		self.assertIn(MANAGER, log.roles_changed)
		self.assertTrue(any("Staff access" in str(c.kwargs.get("subject")) for c in self.mail.call_args_list))

	def test_granting_again_after_a_revoke_and_removing_one_role(self):
		with as_user(self.president):
			staff_access.revoke_access(self.manager, "suspended")
			staff_access.grant_role(self.manager, "Estate Office", "back, in the office")
		self.assertEqual(frappe.db.get_value("User", self.manager, "enabled"), 1)
		self.assertIn("Estate Office", self.roles(self.manager))
		self.assertNotIn(MANAGER, self.roles(self.manager))
		with as_user(self.president):
			staff_access.grant_role(self.manager, "Finance Office", "also keeps the books")
			staff_access.remove_role(self.manager, "Finance Office", "books moved")
		self.assertEqual(self.roles(self.manager) & {"Estate Office", "Finance Office", "Accounts User"}, {"Estate Office"})
		self.assertEqual([r.action for r in self.logs(self.manager)], ["Revoke access", "Grant role", "Grant role", "Remove role"])

	def test_a_gate_login_is_revoked_too(self):
		guard = self.person(roles=["Security Gate"], user_type="Website User")
		with as_user(self.president):
			staff_access.revoke_access(guard, "new guard company")
		self.assertEqual(frappe.db.get_value("User", guard, "enabled"), 0)

	def test_what_the_president_cannot_touch(self):
		boss = self.person(roles=["System Manager", MANAGER])
		other_president = self.person(profile=PRESIDENT)
		resident = self.person(roles=["Customer"], user_type="Website User")
		elsewhere = frappe.get_all("Company", filters={"name": ["!=", self.company]}, pluck="name", limit=1)
		targets = [boss, self.president, self.president.upper(), "Administrator", "Guest", other_president, resident]
		if elsewhere:
			targets.append(self.person(profile=MANAGER, company=elsewhere[0]))
		before = {t: (frappe.db.get_value("User", t, "enabled"), self.roles(t)) for t in targets}
		for target in targets:
			for action in (
				lambda: staff_access.revoke_access(target, "should be refused"),
				lambda: staff_access.remove_role(target, MANAGER, "should be refused"),
				lambda: staff_access.grant_role(target, "Estate Office", "should be refused"),
			):
				with self.subTest(target=target), as_user(self.president), self.assertRaises(frappe.PermissionError):
					action()
		self.assertEqual(before, {t: (frappe.db.get_value("User", t, "enabled"), self.roles(t)) for t in targets})
		self.assertFalse(self.logs(boss))

	def test_only_estate_roles_and_only_with_a_reason(self):
		with as_user(self.president):
			for role in ("System Manager", PRESIDENT, "Accounts Manager"):
				with self.assertRaises(frappe.PermissionError):
					staff_access.grant_role(self.manager, role, "should be refused")
				with self.assertRaises(frappe.PermissionError):
					staff_access.remove_role(self.manager, role, "should be refused")
			with self.assertRaises(frappe.ValidationError):
				staff_access.revoke_access(self.manager, "  ")
		self.assertIn(MANAGER, self.roles(self.manager))
		self.assertEqual(frappe.db.get_value("User", self.manager, "enabled"), 1)

	def test_an_account_disabled_by_somebody_else_is_not_re_enabled(self):
		office = self.person(profile="Estate Office")
		frappe.db.set_value("User", office, "enabled", 0)
		with as_user(self.president), self.assertRaises(frappe.PermissionError):
			staff_access.grant_role(office, "Finance Office", "should be refused")

	def test_nobody_else_can_use_the_actions(self):
		office = self.person(profile="Estate Office")
		system_manager = self.person(roles=["System Manager"])
		for user in (self.manager, system_manager, "Administrator"):
			with self.subTest(user=user), as_user(user), self.assertRaises(frappe.PermissionError):
				staff_access.revoke_access(office, "should be refused")

	def test_the_log_cannot_be_changed(self):
		with as_user(self.president):
			staff_access.revoke_access(self.manager, "left")
		log = frappe.get_doc("Staff Access Log", frappe.db.get_value("Staff Access Log", {"staff_user": self.manager}))
		log.reason = "rewritten"
		with self.assertRaises(frappe.ValidationError):
			log.save(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			log.delete(ignore_permissions=True)
