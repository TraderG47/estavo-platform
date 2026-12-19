"""Every estate role must be able to search Contacts (the email "To"-field
autocomplete, ``frappe.email.get_contact_list``), with or without the
Company User Permission that ``apply_company_user_permission`` creates for
estate staff.

Regression for "Insufficient Permission for Contact": once a doctype has any
Custom DocPerm row Frappe ignores its standard DocPerm rows completely, so
shipping estate-role-only Custom DocPerm rows for Contact silently removed
Contact access from System Manager and every other stock role.
"""

import json
import os
import re

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.auditor import setup as auditor_setup
from estate_ops.utils.role_users import as_user, make_user

ESTATE_ROLES = ("Estate Administrator", "Estate Office", "Finance Office")
# Doctypes the app ships Custom DocPerm rows for that are stock Frappe/ERPNext
# doctypes (their standard permissions must be carried along in the fixture).
STOCK_DOCTYPES = ("Contact", "Customer", "Issue", "Sales Invoice", "Payment Entry")
FLAGS = (
	"read", "write", "create", "delete", "submit", "cancel", "amend",
	"print", "email", "report", "import", "export", "share", "select", "if_owner",
)  # fmt: skip


class TestContactSearchByRole(IntegrationTestCase):
	def setUp(self):
		self.marker = frappe.generate_hash(length=8)
		self.email = f"zz.{self.marker}@contact-search.example"
		frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": f"Searchable{self.marker}",
				"email_ids": [{"email_id": self.email, "is_primary": 1}],
			}
		).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _make_user(self, role, company=None):
		email = f"{role.lower().replace(' ', '.')}.{self.marker}@role-test.example"
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": role,
				"send_welcome_email": 0,
				"enabled": 1,
				"user_type": "System User",
				"roles": [{"role": role}],
			}
		)
		if company:
			user.estate_company = company
		user.insert(ignore_permissions=True)
		return user.name

	def _search_as(self, user):
		from frappe.email import get_contact_list

		frappe.set_user(user)
		self.assertTrue(frappe.has_permission("Contact", "read"), f"{user} cannot read Contact")
		results = get_contact_list(txt=self.marker)
		return [r.value for r in results]

	def test_each_estate_role_can_search_contacts(self):
		for role in ESTATE_ROLES:
			with self.subTest(role=role):
				user = self._make_user(role)
				self.assertIn(self.email, self._search_as(user))
				frappe.set_user("Administrator")

	def test_estate_office_can_write_contacts(self):
		user = self._make_user("Estate Office")
		frappe.set_user(user)
		self.assertTrue(frappe.has_permission("Contact", "write"))

	def test_company_user_permission_does_not_block_contacts(self):
		company = frappe.db.get_value("Company", {}, "name")
		if not company:
			self.skipTest("no Company on this site")
		for role in ESTATE_ROLES:
			with self.subTest(role=role):
				user = self._make_user(role, company=company)
				# apply_company_user_permission hook created the restriction...
				self.assertTrue(
					frappe.db.exists(
						"User Permission", {"user": user, "allow": "Company", "for_value": company}
					)
				)
				# ...and Contact (no Company link field) is still searchable.
				self.assertIn(self.email, self._search_as(user))
				frappe.set_user("Administrator")

	def test_system_manager_can_search_contacts(self):
		user = self._make_user("System Manager")
		self.assertIn(self.email, self._search_as(user))


class TestCustomDocPermKeepsStandardPermissions(IntegrationTestCase):
	"""Guards the bug class behind the Contact error: for each stock doctype
	we override, every standard DocPerm (role, permlevel) must still be
	granted by the Custom DocPerm set, or that role silently loses access."""

	def test_custom_docperms_cover_standard_docperms(self):
		for doctype in STOCK_DOCTYPES:
			custom = {
				(p.role, p.permlevel): p
				for p in frappe.get_all(
					"Custom DocPerm", filters={"parent": doctype}, fields=["role", "permlevel", *FLAGS]
				)
			}
			for std in frappe.get_all(
				"DocPerm", filters={"parent": doctype}, fields=["role", "permlevel", *FLAGS]
			):
				with self.subTest(doctype=doctype, role=std.role, permlevel=std.permlevel):
					row = custom.get((std.role, std.permlevel))
					self.assertIsNotNone(row, f"{doctype}: standard role {std.role} lost its permission")
					for flag in FLAGS:
						if std.get(flag):
							self.assertTrue(
								row.get(flag), f"{doctype}/{std.role}: standard '{flag}' permission dropped"
							)

	def test_system_manager_keeps_access_to_estate_doctypes(self):
		# a real System Manager, not Administrator (Administrator passes every check)
		with as_user(make_user("System Manager")):
			for doctype in ("Unit", "Block", "Building", "Estate Settings", "Contact"):
				with self.subTest(doctype=doctype):
					self.assertTrue(frappe.has_permission(doctype, "read"), f"System Manager cannot read {doctype}")



def fixture_rows():
	path = os.path.join(frappe.get_app_path("estate_ops"), "fixtures", "custom_docperm.json")
	with open(path) as f:
		return json.load(f)


def levels_missing_from(rows, doctypes, role="System Manager"):
	"""[(doctype, permlevel)] where `rows` (Custom DocPerm fixture rows) give `role` no read+write at a level the
	doctype's fields use. The fixture REPLACES a doctype's standard permissions, so a missing level hides its fields."""
	have = {(r["parent"], r.get("permlevel", 0)) for r in rows if r["role"] == role and r.get("read") and r.get("write")}
	parents = {r["parent"] for r in rows}
	missing = []
	for doctype in doctypes:
		if doctype not in parents:
			continue
		for level in sorted({(df.permlevel or 0) for df in frappe.get_meta(doctype).fields} | {0}):
			if (doctype, level) not in have:
				missing.append((doctype, level))
	return missing


class TestSystemManagerAndEstateManagerRights(IntegrationTestCase):
	"""Run as real users: the System Manager and Estate Administrator the people actually log in as."""

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_the_fixture_gives_the_system_manager_read_and_write_at_every_level_the_fields_use(self):
		doctypes = {r["parent"] for r in fixture_rows() if frappe.get_meta(r["parent"]).module == "Estate Ops" and not frappe.get_meta(r["parent"]).istable}  # the stock ones are granted in code
		doctypes -= set(auditor_setup.READ_ONLY_FOR_EVERYONE)  # system-written records: nobody writes them
		self.assertIn("Estate Settings", doctypes)
		self.assertEqual(levels_missing_from(fixture_rows(), doctypes), [])

	def test_that_check_fails_without_the_permission_level_2_rows(self):
		# The regression this guards: the fixture shipped no level-2 row for Estate Settings, so nobody could see the
		# missed-payment checks. Take the rows out and the check must say exactly that.
		without = [r for r in fixture_rows() if not (r["parent"] == "Estate Settings" and r.get("permlevel") == 2)]
		self.assertEqual(levels_missing_from(without, {"Estate Settings"}), [("Estate Settings", 2)])
		without_sm_level_1 = [r for r in fixture_rows() if not (r["parent"] == "Estate Settings" and r.get("permlevel") == 1 and r["role"] == "System Manager")]
		self.assertEqual(levels_missing_from(without_sm_level_1, {"Estate Settings"}), [("Estate Settings", 1)])

	def test_a_system_manager_reads_and_writes_every_permission_level_of_the_estate_doctypes(self):
		user = make_user("System Manager")
		doctypes = frappe.get_all("DocType", filters={"module": "Estate Ops", "istable": 0, "issingle": ["in", [0, 1]]}, pluck="name")
		doctypes += [d for d in auditor_setup.SYSTEM_MANAGER_ERPNEXT if d not in doctypes]
		with as_user(user):
			for doctype in doctypes:
				meta = frappe.get_meta(doctype)
				levels = {(df.permlevel or 0) for df in meta.fields} | {0}
				read, write = set(meta.get_permlevel_access("read")), set(meta.get_permlevel_access("write"))
				with self.subTest(doctype=doctype):
					self.assertLessEqual(levels, read, f"System Manager cannot read level(s) {sorted(levels - read)}")
					if doctype in auditor_setup.READ_ONLY_FOR_EVERYONE:
						self.assertFalse(write, "system-written audit record: nobody edits it by hand")
					else:
						self.assertLessEqual(levels, write, f"System Manager cannot write level(s) {sorted(levels - write)}")

	def test_the_ledger_stays_read_only_for_a_system_manager(self):
		with as_user(make_user("System Manager")):
			self.assertTrue(frappe.has_permission("GL Entry", "read"))
			for right in ("write", "create", "delete"):
				self.assertFalse(frappe.has_permission("GL Entry", right), right)

	def test_a_system_manager_sees_and_edits_the_missed_payment_checks(self):
		with as_user(make_user("System Manager")):
			meta = frappe.get_meta("Estate Settings")
			self.assertIn(2, meta.get_permlevel_access("read"))
			self.assertIn(2, meta.get_permlevel_access("write"))
			self.assertTrue(frappe.has_permission("Estate Settings", "write"))

	def test_the_administrator_writes_estate_settings_but_not_the_checks(self):
		"""Spec 10: the Estate Administrator configures the estate; the missed-payment checks (level 2) and the gateway
		(level 1) stay the Master's. Estate Office and Finance Office do not edit estate settings."""
		with as_user(make_user("Estate Administrator")):
			meta = frappe.get_meta("Estate Settings")
			self.assertTrue(frappe.has_permission("Estate Settings", "write"))
			self.assertFalse(frappe.has_permission("Estate Settings", "create"))
			self.assertEqual(meta.get_permlevel_access("write"), [0])
			self.assertIn(2, meta.get_permlevel_access("read"))
			self.assertNotIn(1, meta.get_permlevel_access("read"))  # the payments section is the Master's
		for role in ("Estate Office", "Finance Office"):
			with as_user(make_user(role)):
				self.assertFalse(frappe.has_permission("Estate Settings", "write"), role)

	def test_the_other_estate_roles_do_not_see_the_missed_payment_checks_or_edit_settings(self):
		for role in ("Estate Office", "Finance Office", "Security Gate", "Customer"):
			with as_user(make_user(role)):
				meta = frappe.get_meta("Estate Settings")
				with self.subTest(role=role):
					self.assertNotIn(2, meta.get_permlevel_access("read"))
					self.assertFalse(frappe.has_permission("Estate Settings", "write"))

	def test_the_security_gate_and_a_resident_have_no_desk_rights_on_the_ledger(self):
		for role in ("Security Gate", "Customer"):
			with as_user(make_user(role)):
				for doctype in ("GL Entry", "Journal Entry", "Payment Entry", "Estate Payment Gateway", "Gateway Transaction"):
					with self.subTest(role=role, doctype=doctype):
						self.assertFalse(frappe.has_permission(doctype, "read"))

	def test_estate_settings_holds_no_secret_in_any_field_the_gateway_user_or_an_auditor_could_read(self):
		import frappe.permissions

		meta = frappe.get_meta("Estate Settings")
		readable_by_gateway = {df.fieldname for df in meta.fields if (df.permlevel or 0) == 0}
		for df in meta.fields:
			if df.fieldname in readable_by_gateway:
				with self.subTest(field=df.fieldname):
					self.assertNotEqual(df.fieldtype, "Password")
					self.assertIsNone(re.search(r"token|secret|api_?key|password|private_key", df.fieldname, re.I))
		# and the data itself: no stored value looks like a credential
		for row in frappe.get_all("Estate Settings", fields=["*"]):
			for field in readable_by_gateway:
				value = str(row.get(field) or "")
				self.assertLess(len(value), 80, f"{field} holds a long value")
		from estate_ops.payments import service_user

		self.assertEqual(frappe.db.exists("Custom DocPerm", {"parent": "Estate Settings", "role": service_user.ROLE, "permlevel": ["!=", 0]}), None)
