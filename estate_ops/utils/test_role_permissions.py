"""Every estate role must be able to search Contacts (the email "To"-field
autocomplete, ``frappe.email.get_contact_list``), with or without the
Company User Permission that ``apply_company_user_permission`` creates for
estate staff.

Regression for "Insufficient Permission for Contact": once a doctype has any
Custom DocPerm row Frappe ignores its standard DocPerm rows completely, so
shipping estate-role-only Custom DocPerm rows for Contact silently removed
Contact access from System Manager and every other stock role.
"""

import frappe
from frappe.tests import IntegrationTestCase

ESTATE_ROLES = ("Estate Manager", "Estate Office", "Estate Accountant")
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
		# (stock Customer/Issue/Sales Invoice/Payment Entry never granted System Manager
		# read in the first place; their standard rows are covered by the test above)
		for doctype in ("Unit", "Block", "Building", "Estate Settings", "Contact"):
			with self.subTest(doctype=doctype):
				perms = frappe.get_all(
					"Custom DocPerm", filters={"parent": doctype, "role": "System Manager", "read": 1}
				)
				self.assertTrue(perms, f"System Manager has no read on {doctype}")

	def test_every_field_permlevel_is_readable_by_system_manager_in_the_custom_docperms(self):
		# Regression: Estate Settings' missed-payment-check fields are permlevel 2, but the Custom DocPerm rows had no
		# level-2 row, so (Custom DocPerm replaces the standard rows) nobody could see the section, and the form's
		# "checks are switched off" warning fired on the unreadable (null -> 0) switch.
		for doctype in ("Unit", "Block", "Building", "Estate Settings", "Contact", "Access Code", "Unit Occupant"):
			levels = {df.permlevel or 0 for df in frappe.get_meta(doctype).fields}
			for level in sorted(levels):
				with self.subTest(doctype=doctype, permlevel=level):
					self.assertTrue(
						frappe.db.exists(
							"Custom DocPerm", {"parent": doctype, "role": "System Manager", "permlevel": level, "read": 1}
						),
						f"System Manager has no read on {doctype} fields at permlevel {level}",
					)

	def test_estate_manager_reads_but_does_not_write_the_missed_payment_checks(self):
		rows = {
			r.permlevel: r
			for r in frappe.get_all(
				"Custom DocPerm", filters={"parent": "Estate Settings", "role": "Estate Manager"}, fields=["permlevel", "read", "write"]
			)
		}
		self.assertTrue(rows[2].read)
		self.assertFalse(rows[2].write)
