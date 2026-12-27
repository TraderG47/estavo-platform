"""Rent module R1b: a building's rent payee. Setting or changing it redirects rent, so it is a request for an Estate President; the subaccount is made only
on approval; an account that is not an owner's needs a reason and carries a warning; the primary owner is told when it is approved."""
import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import approvals
from estate_ops.payments import hooks_client
from estate_ops.rentals import owners, payee
from estate_ops.utils.estate_test_fixtures import make_company
from estate_ops.utils.role_users import make_user

HOLDER = "ALPHA ESTATE RESIDENTS ASSOCIATION"
NUMBER = "0123456789"


class Base(IntegrationTestCase):
	def setUp(self):
		self.company = make_company("Rent R1b Estate")
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		self.owner = f"Alpha Estate Residents Association {frappe.generate_hash(length=4)}"
		frappe.get_doc({"doctype": "Customer", "customer_name": self.owner, "customer_type": "Company"}).insert(ignore_permissions=True)
		frappe.db.set_value("Customer", self.owner, "email_id", "owner@example.com")
		self.building = frappe.get_doc({"doctype": "Building", "building_name": f"PB{frappe.generate_hash(length=5)}", "company": self.company, "building_type": "Flats",
		                                "owners": [{"owner_party": self.owner, "share_percent": 100, "role": "primary", "start_date": "2020-01-01"}]})
		with patch.object(owners, "enabled", return_value=False):
			self.building.insert(ignore_permissions=True)
		p = patch.object(owners, "enabled", return_value=True)
		p.start()
		self.addCleanup(p.stop)
		self.calls, self.stored, self.holder, self.refuse = [], None, HOLDER, None
		self.mail = []
		m = patch.object(frappe, "sendmail", lambda **kw: self.mail.append(kw))
		m.start()
		self.addCleanup(m.stop)
		self.asker, self.president = make_user("Estate Administrator"), make_user("Estate President")

	def fake(self, method, path, body=None):
		self.calls.append((method, path, body))
		if path == "/v1/banks":
			return {"banks": [{"name": "Access Bank", "code": "044"}]}
		if path == "/v1/payee/lookup":
			return {"account_name": self.holder, "account": "******6789"}
		if method == "GET":
			return {"payee": self.stored, "environment": "test", "history": []}
		if self.refuse:
			raise hooks_client.HooksError(self.refuse)
		self.stored = {"bank_code": "044", "account_name": body["confirmed_name"], "account": "******6789", "status": "active", "verified": False, "since": 1, "by": body["by"]}
		return {"payee": self.stored, "environment": "test", "changed": False}

	def posted(self):
		return [c for c in self.calls if c[0] == "POST" and c[1] == "/v1/payee"]

	def ask(self, user=None, reason="", name=HOLDER):
		frappe.set_user(user or self.asker)
		with patch.object(hooks_client, "call", self.fake):
			return payee.save(self.building.name, "044", NUMBER, name, reason)

	def decide(self, request, user=None, reason="", approve=True):
		frappe.set_user(user or self.president)
		with patch.object(hooks_client, "call", self.fake):
			return (approvals.approve if approve else approvals.reject)(request, reason)


class TestTheRules(IntegrationTestCase):
	def test_an_owners_name_matches_the_banks_name(self):
		m = payee.matches_an_owner
		self.assertTrue(m("ALPHA ESTATE RESIDENTS ASSOCIATION", ["Alpha Estate Residents Association"]))
		self.assertTrue(m("ALPHA ESTATE RESIDENTS ASSOC", ["alpha estate residents assoc."]))
		self.assertTrue(m("ADE OLUWASEUN BAKARE", ["Bakare Ade Oluwaseun"]))  # the same words in another order
		self.assertTrue(m("OLUWASEUN ADE", ["Ade Oluwaseun Bakare"]))  # a shorter form of the owner's name
		self.assertFalse(m("KINGS MANAGEMENT LTD", ["Alpha Estate Residents Association"]))
		self.assertFalse(m("ADE", ["Ade Bakare"]))  # one word alone proves nothing
		self.assertFalse(m(HOLDER, []))


class TestAskingForAPayee(Base):
	def test_only_the_president_administrator_and_finance_office_may_ask(self):
		for role in ("Estate Office", "Auditor", "Resident", "Landlord", "Security Gate"):
			with self.subTest(role=role), patch.object(hooks_client, "call", self.fake):
				frappe.set_user(make_user(role))
				with self.assertRaises(frappe.PermissionError):
					payee.banks()

	def test_asking_makes_a_request_for_the_president_and_nothing_else(self):
		out = self.ask()
		req = frappe.get_doc("Approval Request", out["pending"])
		self.assertEqual((req.kind, req.status, req.requested_by, req.reference_name), ("Rent payee", "Pending", self.asker, self.building.name))
		self.assertEqual(self.posted(), [])  # no subaccount yet
		self.assertFalse(frappe.db.get_value("Building", self.building.name, "payee_account"))
		self.assertFalse(frappe.db.exists("Building Payee Change", {"building": self.building.name}))
		self.assertNotIn(NUMBER, json.dumps(req.as_dict(), default=str))  # the number is not in the request's visible fields
		self.assertFalse(out["warning"])

	def test_a_second_request_for_the_same_building_waits_for_the_first(self):
		self.ask()
		with self.assertRaises(frappe.ValidationError):
			self.ask()

	def test_the_name_must_be_the_banks(self):
		with self.assertRaises(frappe.ValidationError):
			self.ask(name="SOMEONE ELSE")

	def test_a_change_needs_a_reason(self):
		self.stored = {"bank_code": "044", "account_name": "OLD", "account": "******1111", "status": "active"}
		with self.assertRaises(frappe.ValidationError):
			self.ask()
		self.assertTrue(self.ask(reason="the association changed banks")["pending"])


class TestAnAccountThatIsNotAnOwners(Base):
	def test_it_needs_a_reason_and_the_approval_carries_a_clear_warning(self):
		self.holder = "KINGS MANAGEMENT LTD"
		with self.assertRaises(frappe.ValidationError):
			self.ask(name="KINGS MANAGEMENT LTD")
		out = self.ask(reason="managing agent", name="KINGS MANAGEMENT LTD")
		self.assertIn("WARNING", out["warning"])
		self.assertIn("managing agent", out["warning"])
		self.assertIn("KINGS MANAGEMENT LTD", frappe.db.get_value("Approval Request", out["pending"], "warning"))

	def test_an_owners_own_account_has_no_warning_and_needs_no_reason(self):
		out = self.ask()
		self.assertEqual(frappe.db.get_value("Approval Request", out["pending"], "warning") or "", "")


class TestTheApproval(Base):
	def test_nobody_approves_their_own_request_and_a_president_asking_needs_another(self):
		own = self.ask(user=self.president)
		with self.assertRaises(frappe.PermissionError):
			self.decide(own["pending"], user=self.president)
		self.assertEqual(self.posted(), [])

	def test_an_administrator_may_not_approve_unless_the_president_asked_and_has_no_other(self):
		out = self.ask()
		with self.assertRaises(frappe.PermissionError):
			self.decide(out["pending"], user=make_user("Estate Administrator"))
		self.assertEqual(self.posted(), [])

	def test_the_presidents_own_request_may_be_approved_by_an_administrator_with_a_reason_when_there_is_no_other_president(self):
		own = self.ask(user=self.president)
		other = make_user("Estate Administrator")
		with patch.object(approvals, "_sole_president", return_value=True), patch.object(approvals, "_told_to_flexsource"):
			with self.assertRaises(frappe.ValidationError):
				self.decide(own["pending"], user=other)  # no reason
			self.decide(own["pending"], user=other, reason="the President is travelling")
		self.assertEqual(len(self.posted()), 1)

	def test_on_approval_the_subaccount_is_made_the_building_shows_it_and_it_is_logged(self):
		out = self.ask(reason="")
		self.assertEqual(self.decide(out["pending"]), "Applied")
		self.assertEqual(len(self.posted()), 1)
		sent = self.posted()[0][2]
		self.assertEqual((sent["account_number"], sent["bank_code"], sent["building"]), (NUMBER, "044", self.building.name))
		self.assertIn(self.asker, sent["by"])
		self.assertIn(self.president, sent["by"])
		row = frappe.db.get_value("Building", self.building.name, ["payee_account_name", "payee_account", "payee_status"], as_dict=True)
		self.assertEqual((row.payee_account_name, row.payee_account, row.payee_status), (HOLDER, "******6789", "active"))
		log = frappe.get_all("Building Payee Change", filters={"building": self.building.name}, fields=["requested_by", "approved_by", "approval_request", "new"])[0]
		self.assertEqual((log.requested_by, log.approved_by, log.approval_request), (self.asker, self.president, out["pending"]))
		self.assertNotIn(NUMBER, str(frappe.db.get_value("Building", self.building.name, "*", as_dict=True)))

	def test_the_number_is_erased_once_the_request_is_decided(self):
		from frappe.utils.password import get_decrypted_password

		out = self.ask()
		self.assertEqual(get_decrypted_password("Approval Request", out["pending"], "payee_account_number"), NUMBER)
		self.decide(out["pending"])
		self.assertFalse(get_decrypted_password("Approval Request", out["pending"], "payee_account_number", raise_exception=False))

	def test_a_rejection_makes_nothing_and_erases_the_number(self):
		from frappe.utils.password import get_decrypted_password

		out = self.ask()
		self.decide(out["pending"], approve=False, reason="not the owner's account")
		self.assertEqual(self.posted(), [])
		self.assertEqual(frappe.db.get_value("Approval Request", out["pending"], "status"), "Rejected")
		self.assertFalse(get_decrypted_password("Approval Request", out["pending"], "payee_account_number", raise_exception=False))
		self.assertFalse(frappe.db.get_value("Building", self.building.name, "payee_account"))

	def test_if_paystack_refuses_on_approval_the_request_stays_pending(self):
		out = self.ask()
		self.refuse = "Paystack: Sorry, We cannot add subaccount at the moment"
		with self.assertRaises(frappe.ValidationError):
			self.decide(out["pending"])
		self.assertEqual(frappe.db.get_value("Approval Request", out["pending"], "status"), "Pending")
		self.assertFalse(frappe.db.get_value("Building", self.building.name, "payee_account"))
		self.assertEqual(self.mail, [])


class TestTellingTheOwner(Base):
	def test_the_primary_owner_gets_the_account_name_bank_last_four_who_asked_and_who_approved(self):
		out = self.ask()
		self.decide(out["pending"])
		self.assertEqual(len(self.mail), 1)
		mail = self.mail[0]
		self.assertEqual(mail["recipients"], ["owner@example.com"])
		for text in (HOLDER, "Access Bank", "******6789", frappe.db.get_value("User", self.asker, "full_name") or self.asker,
		             frappe.db.get_value("User", self.president, "full_name") or self.president):
			self.assertIn(text, mail["message"])
		self.assertNotIn(NUMBER, mail["message"])
		self.assertNotIn(NUMBER, mail["subject"])

	def test_nobody_is_told_before_the_approval(self):
		self.ask()
		self.assertEqual(self.mail, [])

	def test_an_owner_with_no_e_mail_does_not_stop_the_approval(self):
		frappe.db.set_value("Customer", self.owner, "email_id", "")
		out = self.ask()
		self.assertEqual(self.decide(out["pending"]), "Applied")
		self.assertEqual(self.mail, [])
