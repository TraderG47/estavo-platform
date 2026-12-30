"""The Auditor role, an auditor's account, and the System Manager / Estate Administrator rights around Estate Settings.
Every check runs as a real user holding the role, never as Administrator (see utils/role_users.py)."""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from estate_ops.auditor import access_log, setup
from estate_ops.utils.role_users import as_user, make_user

WRITE_RIGHTS = ("write", "create", "submit", "cancel", "delete", "amend")


class TestEstateAuditor(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		setup.after_migrate()  # idempotent; the test site was migrated too

	def setUp(self):
		frappe.set_user("Administrator")
		self.auditor = make_user("Auditor")

	def tearDown(self):
		frappe.set_user("Administrator")

	# --- the role -------------------------------------------------------------------------------------------------
	def test_the_role_asks_for_desk_access_and_two_factor(self):
		role = frappe.db.get_value("Role", setup.ROLE, ["desk_access", "two_factor_auth", "disabled"], as_dict=True)
		self.assertEqual((role.desk_access, role.two_factor_auth, role.disabled), (1, 1, 0))
		self.assertTrue(frappe.db.get_single_value("System Settings", "enable_two_factor_auth"))

	def test_the_auditor_reads_prints_and_exports_exactly_the_listed_doctypes(self):
		listed = list(setup.AUDITOR_DOCTYPES) + list(setup.IN_DOCTYPE_JSON)
		with as_user(self.auditor):
			for doctype in listed:
				for right in ("read", "print", "export", "report"):
					with self.subTest(doctype=doctype, right=right):
						self.assertTrue(frappe.has_permission(doctype, right), f"auditor cannot {right} {doctype}")

	def test_the_auditor_has_no_write_create_submit_cancel_delete_or_amend_on_anything(self):
		# behaviour, on every doctype the auditor can read, plus the closed ones (checked per document below)
		with as_user(self.auditor):
			for doctype in list(setup.AUDITOR_DOCTYPES) + list(setup.IN_DOCTYPE_JSON):
				for right in WRITE_RIGHTS:
					with self.subTest(doctype=doctype, right=right):
						self.assertFalse(frappe.has_permission(doctype, right), f"auditor can {right} {doctype}")
		# structure: no permission row of the role, anywhere, grants more than read / print / export / report
		allowed = set(setup.RIGHTS)
		# a standard row (ERPNext's own Auditor role) counts only where it is in force: on a doctype with no Custom DocPerm
		customised = set(frappe.get_all("Custom DocPerm", distinct=True, pluck="parent"))
		rows = frappe.get_all("Custom DocPerm", filters={"role": setup.ROLE}, fields=["*"]) + [
			r for r in frappe.get_all("DocPerm", filters={"role": setup.ROLE, "parenttype": "DocType"}, fields=["*"]) if r.parent not in customised
		]
		self.assertTrue(rows)
		for row in rows:
			given = {r for r in setup.ALL_RIGHTS if row.get(r)}
			self.assertLessEqual(given, allowed, f"{row.parent} grants {given - allowed}")
			self.assertEqual(row.permlevel, 0, f"{row.parent}: the auditor has no rights above permission level 0")

	def test_the_auditor_has_no_access_to_the_closed_doctypes(self):
		# Frappe's automatic All / Desk User roles can leave a doctype-level right behind (Contact, User), so this
		# asks the way the desk does: list it, open one, create one.
		other = make_user("Estate Administrator")
		with as_user(self.auditor):
			for doctype in setup.NO_ACCESS:
				with self.subTest(doctype=doctype):
					try:
						names = frappe.get_list(doctype, pluck="name", limit=5)
					except frappe.PermissionError:
						names = []
					self.assertLessEqual(set(names), {self.auditor} if doctype == "User" else set(), f"auditor lists {doctype}")
					if doctype in ("User", "Contact", "Role"):
						self.assertFalse(frappe.has_permission("User", "read", doc=other) if doctype == "User" else frappe.has_permission(doctype, "read", doc=frappe.new_doc(doctype)))
						self.assertFalse(frappe.has_permission(doctype, "create", doc=frappe.new_doc(doctype)))
					else:
						self.assertFalse(frappe.has_permission(doctype, "read"), f"auditor can read {doctype}")

	def test_the_auditor_may_read_their_own_user_record_and_change_nothing_on_it(self):
		with as_user(self.auditor):
			own = frappe.get_doc("User", self.auditor)
			self.assertTrue(frappe.has_permission("User", "read", doc=own))
			# Frappe shares a user's own record with them, so "write" may be true; the guarded fields cannot change
			own.auditor_expires_on = add_days(nowdate(), 400)
			with self.assertRaises(frappe.PermissionError):
				own.save()
			own = frappe.get_doc("User", self.auditor)
			own.append("roles", {"role": "System Manager"})
			try:
				own.save()  # refused by our guard, or the role is dropped by Frappe's own role check: either way not granted
			except frappe.PermissionError:
				pass
			frappe.clear_cache(user=self.auditor)
			self.assertNotIn("System Manager", frappe.get_roles(self.auditor))
			own = frappe.get_doc("User", self.auditor)
			own.language = "en"
			own.save()  # an ordinary profile setting is allowed

	def test_the_auditor_opens_the_accounts_reports_and_not_others(self):
		with as_user(self.auditor):
			for name in setup.REPORTS:
				if not frappe.db.exists("Report", name):
					continue
				with self.subTest(report=name):
					self.assertTrue(frappe.get_doc("Report", name).is_permitted(), f"auditor cannot open {name}")
			for other in ("Stock Ledger", "Payment Gateway Reconciliation", "Former Residents"):
				if frappe.db.exists("Report", other):
					with self.subTest(report=other):
						self.assertFalse(frappe.get_doc("Report", other).is_permitted(), f"auditor can open {other}")

	def test_the_reports_kept_from_the_auditor_stay_closed_and_each_is_listed(self):
		"""Every report is either open to the auditor (setup.REPORTS) or on the short list of those that show individuals."""
		with as_user(self.auditor):
			for name in setup.REPORTS_KEPT_FROM_THE_AUDITOR:
				if frappe.db.exists("Report", name):
					with self.subTest(report=name):
						self.assertFalse(frappe.get_doc("Report", name).is_permitted(), f"auditor can open {name}")
		estate_reports = set(frappe.get_all("Report", filters={"module": "Estate Ops", "is_standard": "Yes"}, pluck="name"))
		with as_user(self.auditor):
			closed = {name for name in estate_reports - set(setup.REPORTS_KEPT_FROM_THE_AUDITOR) if not frappe.get_doc("Report", name).is_permitted()}
		self.assertFalse(closed, f"decide for the auditor (open it, or list it as kept): {sorted(closed)}")

	OPEN = ("Access Holds", "Announcement reach", "Collections and Fees", "Collections vs Billed", "Income Excluding LAWMA", "LAWMA Defaulters", "Refunds Due",
	        "Staff actions on related accounts", "Subscriber Payment Log", "Vacant units",
	        "Occupancy board", "Vacancy report", "Rent roll", "Rent arrears", "Lease calendar", "Occupancy rate", "Owner statement")
	CLOSED = ("Access Code History", "Former Residents", "Gate Duty", "Guards without a Gate Guard record", "Message dry run", "Not Opted In", "Ownership conflicts")

	def test_each_estate_report_is_open_or_closed_to_the_auditor_as_gabriel_decided(self):
		"""Q64 (26 Dec): open everything about money or staff conduct, even where it names people; closed only what is personal but not financial."""
		with as_user(self.auditor):
			for name in self.OPEN:
				with self.subTest(open=name):
					self.assertTrue(frappe.get_doc("Report", name).is_permitted(), f"the auditor must open {name}")
			for name in self.CLOSED:
				with self.subTest(closed=name):
					self.assertFalse(frappe.get_doc("Report", name).is_permitted(), f"the auditor must not open {name}")
		self.assertEqual(set(self.CLOSED), set(setup.REPORTS_KEPT_FROM_THE_AUDITOR))

	def test_staff_actions_on_related_accounts_is_for_the_administrator_the_president_the_finance_office_and_the_auditor(self):
		from estate_ops import roles

		report = frappe.get_doc("Report", "Staff actions on related accounts")
		for role, expected in ((roles.ADMIN, True), (roles.PRESIDENT, True), (roles.FINANCE, True), (roles.AUDITOR, True), (roles.OFFICE, False), (roles.GATE, False)):
			user = make_user(role)
			with self.subTest(role=role), as_user(user):
				self.assertEqual(bool(report.is_permitted()), expected)
				if expected:
					self.assertTrue(frappe.has_permission("Staff Action Log", "read"))

	def test_the_auditor_runs_the_two_reports_that_name_people_and_still_cannot_write(self):
		from frappe.desk.query_report import run

		with as_user(self.auditor):
			for name in ("Staff actions on related accounts", "Subscriber Payment Log"):
				with self.subTest(report=name):
					self.assertIn("columns", run(name, filters={}))
			self.assertTrue(frappe.has_permission("Staff Action Log", "read"))
			self.assertFalse(frappe.has_permission("Staff Action Log", "write"))
			self.assertFalse(frappe.has_permission("Staff Action Log", "delete"))

	def test_the_auditor_can_run_the_general_ledger_and_the_estate_report(self):
		from frappe.desk.query_report import run

		company = frappe.db.get_value("Company", {}, "name")
		with as_user(self.auditor):
			result = run("General Ledger", filters={"company": company, "from_date": add_days(nowdate(), -30), "to_date": nowdate(), "group_by": "Group by Voucher (Consolidated)"})
			self.assertIn("columns", result)
			result = run("Collections vs Billed", filters={"company": company, "from_date": add_days(nowdate(), -30), "to_date": nowdate()})
			self.assertIn("columns", result)

	# --- the desk ---------------------------------------------------------------------------------------------------
	def test_the_auditors_desk_shows_the_audit_workspace_only(self):
		from frappe.desk.desktop import get_workspaces

		self.assertEqual(frappe.db.get_value("User", self.auditor, "default_workspace"), setup.AUDIT_WORKSPACE)
		with as_user(self.auditor):
			names = {p["name"] for p in get_workspaces()["pages"]}
		self.assertEqual(names, {setup.AUDIT_WORKSPACE})

	def test_the_audit_workspace_is_for_the_auditor_and_the_system_manager(self):
		roles = {r.role for r in frappe.get_doc("Workspace", setup.AUDIT_WORKSPACE).roles}
		self.assertEqual(roles, {setup.ROLE, "System Manager"})
		for kind, name in ((s.type, s.link_to) for s in frappe.get_doc("Workspace", setup.AUDIT_WORKSPACE).shortcuts):
			self.assertTrue(frappe.db.exists("DocType" if kind == "DocType" else "Report", name))

	# --- the account ------------------------------------------------------------------------------------------------
	def _doc(self, **values):
		base = {"doctype": "User", "email": f"aud.{frappe.generate_hash(length=6)}@role-test.example", "first_name": "Aud", "send_welcome_email": 0, "user_type": "System User", "roles": [{"role": setup.ROLE}], "auditor_expires_on": add_days(nowdate(), 10)}
		base.update(values)
		return frappe.get_doc(base)

	def test_an_auditor_account_needs_an_expiry_date(self):
		with self.assertRaises(frappe.ValidationError):
			self._doc(auditor_expires_on=None).insert(ignore_permissions=True)

	def test_an_auditor_account_cannot_be_enabled_with_a_date_in_the_past(self):
		with self.assertRaises(frappe.ValidationError):
			self._doc(auditor_expires_on=add_days(nowdate(), -1)).insert(ignore_permissions=True)

	def test_an_auditor_holds_no_other_role_and_is_a_system_user(self):
		with self.assertRaises(frappe.ValidationError):
			self._doc(roles=[{"role": setup.ROLE}, {"role": "Estate Administrator"}]).insert(ignore_permissions=True)
		doc = self._doc(user_type="Website User").insert(ignore_permissions=True)  # Frappe promotes a desk role to System User
		self.assertEqual(doc.user_type, "System User")

	def test_an_auditor_without_the_site_two_factor_switch_is_refused(self):
		frappe.db.set_single_value("System Settings", "enable_two_factor_auth", 0)
		try:
			frappe.clear_cache()
			with self.assertRaises(frappe.ValidationError):
				self._doc().insert(ignore_permissions=True)
		finally:
			frappe.db.set_single_value("System Settings", "enable_two_factor_auth", 1)
			frappe.clear_cache()

	def test_two_factor_applies_to_the_auditor_and_to_nobody_else(self):
		from frappe.twofactor import two_factor_is_enabled_for_

		self.assertTrue(two_factor_is_enabled_for_(self.auditor))
		for role in ("System Manager", "Estate Administrator", "Estate Office", "Finance Office"):
			self.assertFalse(two_factor_is_enabled_for_(make_user(role)), role)

	def test_the_expiry_job_disables_an_expired_auditor_and_leaves_a_current_one(self):
		current = make_user("Auditor")
		frappe.db.set_value("User", self.auditor, "auditor_expires_on", add_days(nowdate(), -1))
		setup.disable_expired()
		self.assertEqual(frappe.db.get_value("User", self.auditor, "enabled"), 0)
		self.assertEqual(frappe.db.get_value("User", current, "enabled"), 1)

	def test_an_expired_auditor_cannot_log_in_or_make_a_request_before_the_job_runs(self):
		frappe.db.set_value("User", self.auditor, "auditor_expires_on", add_days(nowdate(), -1))
		frappe.set_user(self.auditor)
		with self.assertRaises(frappe.AuthenticationError):
			setup.auth_hook()
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("User", self.auditor, "enabled"), 0)

	# --- the Access Log ---------------------------------------------------------------------------------------------
	def _logged(self, user, cmd, form):
		before = frappe.db.count("Access Log", {"user": user})
		frappe.set_user(user)
		frappe.local.form_dict = frappe._dict(cmd=cmd, **form)
		try:
			access_log.before_request()
		finally:
			frappe.set_user("Administrator")
			frappe.local.form_dict = frappe._dict()
		return frappe.db.count("Access Log", {"user": user}) - before

	def test_an_auditors_reads_and_report_runs_and_exports_are_logged(self):
		unit = frappe.db.get_value("Unit", {}, "name") or "x"
		self.assertEqual(self._logged(self.auditor, "frappe.desk.form.load.getdoc", {"doctype": "Unit", "name": unit}), 1)
		self.assertEqual(self._logged(self.auditor, "frappe.desk.reportview.get", {"doctype": "Sales Invoice", "filters": "[]"}), 1)
		self.assertEqual(self._logged(self.auditor, "frappe.desk.query_report.run", {"report_name": "General Ledger", "filters": "{}"}), 1)
		self.assertEqual(self._logged(self.auditor, "frappe.desk.query_report.export_query", {"report_name": "General Ledger", "filters": "{}"}), 1)
		row = frappe.get_all("Access Log", filters={"user": self.auditor}, fields=["export_from", "reference_document", "report_name", "method"], order_by="creation asc")
		self.assertEqual([r.method for r in row], ["Read", "Read", "Read", "Export"])
		self.assertEqual((row[0].export_from, row[0].reference_document), ("Unit", unit))

	def test_other_users_reads_are_not_logged_and_unwatched_calls_are_not_logged(self):
		for role in ("Estate Administrator", "System Manager"):
			user = make_user(role)
			self.assertEqual(self._logged(user, "frappe.desk.form.load.getdoc", {"doctype": "Unit", "name": "x"}), 0, role)
		self.assertEqual(self._logged(self.auditor, "frappe.desk.search.search_link", {"doctype": "Unit"}), 0)

	# --- Customer's mirrored contact details ----------------------------------------------------------------------
	def test_the_auditor_does_not_see_a_customers_phone_and_email_but_staff_do(self):
		from frappe.desk.form.load import getdoc

		customer = frappe.db.get_value("Customer", {}, "name")
		if not customer:
			self.skipTest("no Customer on the test site")
		frappe.db.set_value("Customer", customer, {"mobile_no": "08000000001", "email_id": "x@example.com"}, update_modified=False)
		for role, sees in (("Auditor", False), ("Estate Administrator", True), ("Finance Office", True), ("System Manager", True)):
			user = self.auditor if role == "Auditor" else make_user(role)
			with as_user(user):
				getdoc("Customer", customer)
				doc = frappe.response.docs[-1]
			with self.subTest(role=role):
				self.assertEqual(bool(doc.get("mobile_no")), sees)
				self.assertEqual(bool(doc.get("email_id")), sees)

	def test_the_denial_hooks_leave_everyone_else_alone(self):
		# A has_permission hook that returns None denies: these hooks must return True for everybody who is not an auditor.
		contact = frappe.get_doc({"doctype": "Contact", "first_name": "Hook Check"}).insert(ignore_permissions=True)
		for role in ("Estate Administrator", "System Manager"):
			with as_user(make_user(role)):
				with self.subTest(role=role):
					self.assertTrue(frappe.has_permission("Contact", "read", doc=contact))
					self.assertIn(contact.name, frappe.get_list("Contact", pluck="name", filters={"name": contact.name}))
		with as_user(make_user("System Manager")):
			self.assertTrue(frappe.has_permission("User", "read", doc=frappe.get_doc("User", self.auditor)))
			self.assertTrue(frappe.has_permission("Role", "read", doc=frappe.get_doc("Role", "Estate Administrator")))
			self.assertTrue(frappe.get_list("Role", pluck="name"))

	def test_administrator_is_never_treated_as_an_auditor(self):
		# Administrator holds every role, Auditor included: the denial hooks must not catch it
		frappe.set_user("Administrator")
		self.assertEqual(setup.contact_permission_query("Administrator"), "")
		self.assertEqual(setup.user_permission_query("Administrator"), "")
		self.assertEqual(setup.role_permission_query("Administrator"), "")
		self.assertTrue(frappe.get_list("Contact", limit=1, pluck="name") is not None)
		self.assertTrue(frappe.get_list("Role", limit=1, pluck="name"))
		self.assertTrue(frappe.get_list("User", limit=2, pluck="name"))
		self.assertEqual(self._logged("Administrator", "frappe.desk.form.load.getdoc", {"doctype": "Unit", "name": "x"}), 0)
