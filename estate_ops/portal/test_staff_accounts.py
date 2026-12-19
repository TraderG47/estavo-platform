"""Spec §7 / §7a: staff account rules, separate resident logins, self-dealing guards."""

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.portal import self_dealing
from estate_ops.portal.accounts_policy import validate_user
from estate_ops.portal.website_users import ensure_website_user, is_staff_user
from estate_ops.utils.estate_test_fixtures import add_occupant, make_company, make_contact, make_customer, make_unit, unique_phone

LOG = "Staff Action Log"


def make_user(email, roles, user_type="System User"):
	if frappe.db.exists("User", email):
		frappe.delete_doc("User", email, force=True, ignore_permissions=True)
	doc = frappe.get_doc(
		{"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0, "user_type": user_type,
		 "roles": [{"role": r} for r in roles]}
	)
	doc.flags.ignore_permissions = True
	return doc.insert()


class StaffBase(IntegrationTestCase):
	def setUp(self):
		self.company = make_company()
		self.unit = make_unit(self.company)
		self.customer = make_customer("Staff Household")
		self.contact = make_contact("Sade", unique_phone())
		tag = frappe.generate_hash(length=5)
		self.staff = make_user(f"office.{tag}@example.com", ["Estate Office"]).name
		self.other = make_user(f"mgr.{tag}@example.com", ["Estate Administrator"]).name
		add_occupant(self.unit, self.contact, self.customer, role="Primary Resident", is_primary=1)
		frappe.db.set_value("Contact", self.contact.name, "staff_user", self.staff)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def logs(self, **filters):
		return frappe.get_all(LOG, filters=filters, fields=["outcome", "action", "acted_by", "customer"])


class TestUserRules(StaffBase):
	def test_staff_roles_need_system_user(self):
		doc = frappe.new_doc("User")
		doc.update({"email": "x1@example.com", "user_type": "Website User"})
		doc.append("roles", {"role": "Estate Administrator"})
		with self.assertRaises(frappe.ValidationError):
			validate_user(doc)

	def test_guard_is_a_website_user(self):
		guard = make_user(f"guard.{frappe.generate_hash(length=5)}@example.com", ["Security Gate"], "Website User")
		self.assertEqual(guard.user_type, "Website User")
		guard.user_type = "System User"
		with self.assertRaises(frappe.ValidationError):
			validate_user(guard)

	def test_staff_login_loses_customer_role(self):
		doc = frappe.new_doc("User")
		doc.update({"email": "x2@example.com", "user_type": "System User"})
		doc.append("roles", {"role": "Estate Office"})
		doc.append("roles", {"role": "Customer"})
		validate_user(doc)
		self.assertEqual([r.role for r in doc.roles], ["Estate Office"])

	def test_erpnext_hook_cannot_give_a_staff_login_the_customer_role(self):
		# A Customer-linked Contact carries the staff email: ERPNext's on_update hook
		# would add Customer to the staff User. It must not stick.
		customer = make_customer("Shared Email Household")
		contact = make_contact("Shared", unique_phone())
		doc = frappe.get_doc("Contact", contact.name)
		doc.append("email_ids", {"email_id": self.staff, "is_primary": 1})
		doc.save(ignore_permissions=True)
		user = frappe.get_doc("User", self.staff)
		user.first_name = "Renamed"
		user.save(ignore_permissions=True)
		self.assertNotIn("Customer", frappe.get_roles(self.staff))

	def test_resident_login_is_fine(self):
		doc = frappe.new_doc("User")
		doc.update({"email": "x3@example.com", "user_type": "Website User"})
		doc.append("roles", {"role": "Customer"})
		validate_user(doc)  # no error


class TestSeparateResidentLogin(StaffBase):
	def test_resident_login_never_reuses_staff_user(self):
		frappe.db.set_value("Contact", self.contact.name, "user", self.staff)  # the 7a clash
		contact = frappe.get_doc("Contact", self.contact.name)
		contact.append("email_ids", {"email_id": self.staff, "is_primary": 1})
		contact.save(ignore_permissions=True)
		login = ensure_website_user(self.contact.name, self.customer.name)
		self.assertNotEqual(login, self.staff)
		self.assertEqual(frappe.db.get_value("User", login, "user_type"), "Website User")
		self.assertIn("Customer", frappe.get_roles(login))
		self.assertEqual(frappe.db.get_value("Contact", self.contact.name, "staff_user"), self.staff)
		self.assertTrue(is_staff_user(self.staff))
		# the staff login is untouched
		self.assertEqual(frappe.db.get_value("User", self.staff, "user_type"), "System User")
		self.assertNotIn("Customer", frappe.get_roles(self.staff))

	def test_matching_work_email_gets_placeholder(self):
		contact = frappe.get_doc("Contact", self.contact.name)
		contact.append("email_ids", {"email_id": self.staff, "is_primary": 1})
		contact.save(ignore_permissions=True)
		login = ensure_website_user(self.contact.name, self.customer.name)
		self.assertNotEqual(login, self.staff)
		self.assertTrue(frappe.db.get_value("User", login, "is_placeholder_email"))


class TestGuards(StaffBase):
	def test_related_customers(self):
		self.assertIn(self.customer.name, self_dealing.customers_of_contact(self.contact.name))
		self.assertEqual(self_dealing.related_staff(self.customer.name), {self.staff})

	def test_refuses_related_staff_with_reason_and_logs(self):
		frappe.set_user(self.staff)
		with self.assertRaises(frappe.PermissionError) as ctx:
			self_dealing.check("Test action", [self.customer.name], "Customer", self.customer.name)
		self.assertIn("your own household", str(ctx.exception))
		frappe.set_user("Administrator")
		rows = self.logs(outcome="Refused (own household)", acted_by=self.staff)
		self.assertEqual(len(rows), 1)

	def test_message_names_system_manager_when_single_estate_manager(self):
		frappe.db.set_value("User", self.other, "enabled", 0)
		managers = frappe.db.sql("select count(distinct hr.parent) from `tabHas Role` hr join tabUser u on u.name=hr.parent where hr.role='Estate Administrator' and u.enabled=1 and u.user_type='System User'")[0][0]
		message = self_dealing.refusal_message()
		self.assertIn("A System Manager" if managers <= 1 else "Another Estate Administrator", message)

	def test_other_user_allowed_and_logged(self):
		frappe.set_user(self.other)
		self_dealing.check("Test action", [self.customer.name], "Customer", self.customer.name)
		frappe.set_user("Administrator")
		self.assertEqual(len(self.logs(outcome="Done by another user", acted_by=self.other)), 1)

	def test_administrator_is_exempt_but_logged(self):
		self_dealing.check("Test action", [self.customer.name], "Customer", self.customer.name)
		self.assertEqual(len(self.logs(outcome="Done by Administrator")), 1)

	def test_unrelated_customer_is_not_logged_or_blocked(self):
		other = make_customer("Unrelated Household")
		frappe.set_user(self.staff)
		self_dealing.check("Test action", [other.name], "Customer", other.name)
		frappe.set_user("Administrator")
		self.assertEqual(self.logs(customer=other.name), [])

	def test_system_manager_is_not_exempt(self):
		sm = make_user(f"sm.{frappe.generate_hash(length=5)}@example.com", ["System Manager"]).name
		other = make_contact("Sys", unique_phone())
		frappe.db.set_value("Contact", other.name, "staff_user", sm)
		cust = make_customer("SM Household")
		unit = make_unit(self.company)
		add_occupant(unit, other, cust, role="Primary Resident", is_primary=1)
		frappe.set_user(sm)
		with self.assertRaises(frappe.PermissionError):
			self_dealing.check("Test action", [cust.name], "Customer", cust.name)

	# -- each guarded action ---------------------------------------------------

	def _doc(self, **kw):
		return frappe._dict(kw, doctype=kw.pop("doctype", "X"), name="N1")

	def test_accountant_cannot_submit_payment_or_journal_for_own_customer(self):
		frappe.set_user(self.staff)
		with self.assertRaises(frappe.PermissionError):
			self_dealing.payment_entry(self._doc(doctype="Payment Entry", party_type="Customer", party=self.customer.name), "before_submit")
		with self.assertRaises(frappe.PermissionError):
			self_dealing.journal_entry(self._doc(doctype="Journal Entry", accounts=[frappe._dict(party_type="Customer", party=self.customer.name)]), "before_submit")

	def test_credit_note_write_off_cancel_amend_refused(self):
		frappe.set_user(self.staff)
		inv = dict(doctype="Sales Invoice", customer=self.customer.name)
		for fn, extra in (
			(self_dealing.sales_invoice_submit, {"is_return": 1}),
			(self_dealing.sales_invoice_submit, {"write_off_amount": 50}),
			(self_dealing.sales_invoice_cancel, {}),
		):
			with self.assertRaises(frappe.PermissionError):
				fn(self._doc(**inv, **extra), "before_submit")
		amended = self._doc(**inv, amended_from="OLD")
		amended.is_new = lambda: True
		with self.assertRaises(frappe.PermissionError):
			self_dealing.sales_invoice_amend(amended)

	def test_ordinary_invoice_submit_is_not_guarded(self):
		frappe.set_user(self.staff)
		self_dealing.sales_invoice_submit(self._doc(doctype="Sales Invoice", customer=self.customer.name), "before_submit")

	def test_status_override_on_own_customer_refused(self):
		frappe.set_user(self.staff)
		customer = frappe.get_doc("Customer", self.customer.name)
		customer.estate_status_override = "Force Active"
		with self.assertRaises(frappe.PermissionError):
			customer.save(ignore_permissions=True)

	def test_status_override_by_another_user_allowed(self):
		frappe.set_user(self.other)
		customer = frappe.get_doc("Customer", self.customer.name)
		customer.estate_status_override = "Force Active"
		customer.save(ignore_permissions=True)
		frappe.set_user("Administrator")
		self.assertTrue(self.logs(action="Change account status override", acted_by=self.other))

	def test_own_household_occupant_changes_refused(self):
		frappe.set_user(self.staff)
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.occupants[0].can_generate_codes = 0 if unit.occupants[0].can_generate_codes else 1
		unit.occupants[0].active_to = frappe.utils.today()
		with self.assertRaises(frappe.PermissionError):
			unit.save(ignore_permissions=True)

	def test_self_grant_of_special_codes_refused(self):
		frappe.set_user(self.staff)
		unit = frappe.get_doc("Unit", self.unit.name)
		unit.occupants[0].can_generate_special_codes = 1
		with self.assertRaises(frappe.PermissionError):
			unit.save(ignore_permissions=True)

	def test_issuing_a_desk_code_for_own_unit_refused(self):
		from estate_ops.access.service import issue_code_as_staff

		frappe.set_user(self.staff)
		with self.assertRaises(frappe.PermissionError):
			issue_code_as_staff(self.unit.name, "Plumber")

	def test_other_staff_can_issue_code_for_that_unit(self):
		from estate_ops.access.service import issue_code_as_staff

		frappe.set_user(self.other)
		self.assertTrue(issue_code_as_staff(self.unit.name, "Plumber")["code"])

	def test_log_is_append_only(self):
		self_dealing.check("Test action", [self.customer.name], "Customer", self.customer.name)
		name = self.logs()[0]
		row = frappe.get_all(LOG, limit=1, pluck="name")[0]
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc(LOG, row, force=True, ignore_permissions=True)

	def test_report_lists_entries_for_managers_only(self):
		from estate_ops.estate_ops.report.staff_actions_on_related_accounts.staff_actions_on_related_accounts import execute

		self_dealing.check("Test action", [self.customer.name], "Customer", self.customer.name)
		frappe.set_user(self.other)
		_, data = execute({"customer": self.customer.name})
		self.assertEqual(len(data), 1)
		frappe.set_user(self.staff)
		with self.assertRaises(frappe.PermissionError):
			execute({})
