"""Rent module R1b: a building's rent payee, set through estavo-hooks; the site keeps only the account name and the last four digits."""
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.payments import hooks_client
from estate_ops.rentals import owners, payee
from estate_ops.utils.estate_test_fixtures import make_company
from estate_ops.utils.role_users import make_user

PAYEE = {"bank_code": "044", "account_name": "ALPHA ASSOCIATION", "account": "******6789", "status": "active", "verified": False, "since": 1, "by": "x"}


class TestRentPayee(IntegrationTestCase):
	def setUp(self):
		self.company = make_company("Rent R1b Estate")
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		self.building = frappe.get_doc({"doctype": "Building", "building_name": f"PB{frappe.generate_hash(length=5)}", "company": self.company, "building_type": "Flats"})
		with patch.object(owners, "enabled", return_value=False):
			self.building.insert(ignore_permissions=True)
		p = patch.object(owners, "enabled", return_value=True)
		p.start()
		self.addCleanup(p.stop)
		self.calls = []
		self.stored = None

	def fake(self, method, path, body=None):
		self.calls.append((method, path, body))
		if path == "/v1/banks":
			return {"banks": [{"name": "Access Bank", "code": "044"}]}
		if path.startswith("/v1/payee/lookup"):
			return {"account_name": "ALPHA ASSOCIATION", "account": "******6789"}
		if method == "GET":
			return {"payee": self.stored, "environment": "test", "history": []}
		self.stored = PAYEE
		return {"payee": PAYEE, "environment": "test", "changed": False}

	def as_(self, role):
		frappe.set_user(make_user(role))

	def test_only_the_president_administrator_and_finance_office_may(self):
		for role in ("Estate Office", "Auditor", "Resident", "Landlord", "Security Gate"):
			self.as_(role)
			with self.subTest(role=role), patch.object(hooks_client, "call", self.fake), self.assertRaises(frappe.PermissionError):
				payee.banks()
		for role in ("Estate President", "Estate Administrator", "Finance Office"):
			self.as_(role)
			with self.subTest(role=role), patch.object(hooks_client, "call", self.fake):
				self.assertEqual(payee.banks()[0]["code"], "044")

	def test_where_rentals_are_off_nothing_can_be_set(self):
		self.as_("Estate Administrator")
		with patch.object(owners, "enabled", return_value=False), patch.object(hooks_client, "call", self.fake), self.assertRaises(frappe.ValidationError):
			payee.save(self.building.name, "044", "0123456789", "ALPHA ASSOCIATION")
		self.assertEqual(self.calls, [])

	def test_the_first_payee_is_saved_with_the_name_and_last_four_only_and_logged(self):
		self.as_("Estate Administrator")
		with patch.object(hooks_client, "call", self.fake):
			out = payee.save(self.building.name, "044", "0123456789", "ALPHA ASSOCIATION")
		self.assertFalse(out["changed"])
		row = frappe.db.get_value("Building", self.building.name, ["payee_account_name", "payee_account", "payee_status", "payee_environment"], as_dict=True)
		self.assertEqual((row.payee_account_name, row.payee_account, row.payee_status, row.payee_environment), ("ALPHA ASSOCIATION", "******6789", "active", "test"))
		self.assertNotIn("0123456789", str(frappe.db.get_value("Building", self.building.name, "*", as_dict=True)))
		log = frappe.get_all("Building Payee Change", filters={"building": self.building.name}, fields=["previous", "new", "reason", "changed_by"])
		self.assertEqual((log[0].previous, log[0].new, log[0].reason), ("", "ALPHA ASSOCIATION (******6789)", "first payee"))
		self.assertNotIn("0123456789", str(self.calls[:1]))  # the lookup of the old payee carries no number

	def test_a_change_needs_a_reason_and_is_logged_with_before_and_after(self):
		self.as_("Finance Office")
		with patch.object(hooks_client, "call", self.fake):
			payee.save(self.building.name, "044", "0123456789", "ALPHA ASSOCIATION")
			with self.assertRaises(frappe.ValidationError):
				payee.save(self.building.name, "044", "0999999999", "ALPHA ASSOCIATION", "")
			out = payee.save(self.building.name, "044", "0999999999", "ALPHA ASSOCIATION", "the association changed banks")
		self.assertTrue(out["changed"])
		log = frappe.get_all("Building Payee Change", filters={"building": self.building.name}, fields=["previous", "reason"], order_by="creation desc")
		self.assertEqual(len(log), 2)
		self.assertIn("(******6789)", [r.previous for r in log][0] + [r.previous for r in log][1])

	def test_the_log_cannot_be_deleted(self):
		self.as_("Estate Administrator")
		with patch.object(hooks_client, "call", self.fake):
			payee.save(self.building.name, "044", "0123456789", "ALPHA ASSOCIATION")
		frappe.set_user("Administrator")
		name = frappe.get_all("Building Payee Change", filters={"building": self.building.name}, pluck="name")[0]
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("Building Payee Change", name, force=True)

	def test_a_hooks_refusal_reaches_the_person_in_words_and_changes_nothing(self):
		self.as_("Estate Administrator")

		def refuse(method, path, body=None):
			if method == "GET":
				return {"payee": None}
			raise hooks_client.HooksError("the name you confirmed is not the one the bank holds for that account (X)")
		with patch.object(hooks_client, "call", refuse), self.assertRaises(frappe.ValidationError):
			payee.save(self.building.name, "044", "0123456789", "WRONG")
		self.assertFalse(frappe.db.get_value("Building", self.building.name, "payee_account"))
		self.assertFalse(frappe.db.exists("Building Payee Change", {"building": self.building.name}))
