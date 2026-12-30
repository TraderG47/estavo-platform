"""Rent module R5c: the Certificate of Exit: issued when the move-out is settled, blocked while money is owed (the default) or issued with the balance and a reason, and a public page that confirms only that it is genuine."""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from estate_ops.rentals import exits, invoicing, moveout
from estate_ops.rentals.test_moveout import MoveBase


class TestIssuing(MoveBase):
	def setUp(self):
		super().setUp()
		p = patch.object(frappe, "sendmail")
		self.mail = p.start()
		self.addCleanup(p.stop)

	def moved(self, owe=False):
		if owe:
			self.invoiced()  # 250,000 rent owed against a 100,000 deposit: 150,000 owed
		return moveout.record(self.doc.name, today())

	def test_nothing_owed_issues_the_certificate_at_once_with_a_number_pdf_and_lease_document(self):
		name = self.moved()
		out = exits.settle_and_certify(name, "Deposit refunded by transfer")
		self.assertFalse(out["blocked"])
		cert = frappe.get_doc("Exit Certificate", out["certificate"])
		self.assertEqual((cert.status, cert.move_out, frappe.db.get_value("Lease Move Out", name, "certificate")), ("Issued", name, cert.name))
		self.assertRegex(cert.name, r"^EXC-\d{4}-\d{5}$")
		self.assertTrue(cert.certificate_file.endswith(".pdf"))
		self.assertTrue(frappe.db.exists("Lease Document", {"lease": self.doc.name, "doc_type": "Exit certificate"}))
		self.assertTrue(self.mail.called or not frappe.db.get_value("Customer", self.renters[0], "email_id"))

	def test_money_owed_blocks_the_certificate_by_default(self):
		name = self.moved(owe=True)
		out = exits.settle_and_certify(name, "Landlord keeps the deposit against the rent")
		self.assertEqual((out["blocked"], out["certificate"], out["owed"]), (True, None, 150000.0))
		self.assertEqual(frappe.db.get_value("Lease Move Out", name, "status"), "Settled")
		with self.assertRaisesRegex(frappe.ValidationError, "still owed"):
			exits.issue_certificate(name)

	def test_a_blocked_certificate_is_released_when_the_balance_is_paid(self):
		name = self.moved(owe=True)
		exits.settle_and_certify(name, "Deposit applied")
		cert = frappe.get_doc("Exit Certificate", exits.issue_certificate(name, balance_cleared=1))
		self.assertEqual((cert.status, cert.balance_amount), ("Issued", 0))

	def test_issuing_with_the_balance_needs_a_reason_and_then_waits_for_approval(self):
		name = self.moved(owe=True)
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			exits.settle_and_certify(name, "Deposit applied", issue_with_balance=1, reason="")
		self.assertEqual(frappe.db.get_value("Lease Move Out", name, "status"), "Recorded")  # nothing was settled by the refused call
		out = exits.settle_and_certify(name, "Deposit applied", issue_with_balance=1, reason="The renter is emigrating; the landlord agreed to pursue the balance")
		self.assertEqual((out["certificate"], out["blocked"], frappe.db.get_value("Lease Move Out", name, "status")), (None, True, "Settled"))
		req = frappe.get_doc("Approval Request", out["pending"])
		self.assertEqual((req.kind, req.status, req.amount, req.reference_name), ("Exit certificate with a balance", "Pending", 150000.0, name))
		self.assertIn("emigrating", req.payload)
		with self.assertRaisesRegex(frappe.ValidationError, "already waiting"):
			exits.issue_certificate(name, issue_with_balance=1, reason="asking again")

	def test_the_estate_president_approves_and_the_certificate_is_issued_with_the_balance_and_the_owner_is_told(self):
		from estate_ops import approvals
		from estate_ops.utils.role_users import make_user

		name = self.moved(owe=True)
		out = exits.settle_and_certify(name, "Deposit applied", issue_with_balance=1, reason="The landlord agreed to pursue the balance")
		self.mail.reset_mock()
		with patch.object(exits, "primary_owner_of", return_value=self.renters[1]):
			frappe.db.set_value("Customer", self.renters[1], "email_id", "owner@estavo.example")
			frappe.set_user(make_user("Estate President"))
			self.assertEqual(approvals.approve(out["pending"]), "Applied")
			frappe.set_user("Administrator")
		cert = frappe.get_doc("Exit Certificate", frappe.db.get_value("Lease Move Out", name, "certificate"))
		self.assertEqual((cert.status, cert.balance_amount), ("Issued with a balance", 150000.0))
		self.assertIn("The landlord agreed to pursue the balance", cert.balance_reason)
		self.assertIn("Outstanding balance", exits.certificate_html(cert, "https://x/exit-check/y"))
		self.assertTrue(any("owner@estavo.example" in (c.kwargs.get("recipients") or []) for c in self.mail.call_args_list))  # the owner is told

	def test_a_rejected_request_leaves_the_certificate_blocked_and_it_can_still_be_released_when_paid(self):
		from estate_ops import approvals
		from estate_ops.utils.role_users import make_user

		name = self.moved(owe=True)
		out = exits.settle_and_certify(name, "Deposit applied", issue_with_balance=1, reason="please")
		frappe.set_user(make_user("Estate President"))
		self.assertEqual(approvals.reject(out["pending"], "Not while rent is owed"), "Rejected")
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.get_value("Lease Move Out", name, "certificate"))
		self.assertEqual(frappe.db.get_value("Exit Certificate", {"move_out": name}), None)
		self.assertTrue(exits.issue_certificate(name, balance_cleared=1))

	def test_in_a_rental_business_only_the_primary_owner_decides(self):
		from estate_ops import approvals
		from estate_ops.utils.role_users import make_user

		name = self.moved(owe=True)
		with patch.object(exits, "rental_business", return_value=True), patch.object(exits, "_tell_owner_to_decide") as told:
			out = exits.settle_and_certify(name, "Deposit applied", issue_with_balance=1, reason="The owner agreed")
			self.assertTrue(told.called)
			frappe.set_user(make_user("Estate President"))
			with self.assertRaisesRegex(frappe.PermissionError, "primary owner"):
				approvals.approve(out["pending"])  # the President's screen refuses it
			frappe.set_user("Administrator")
			with patch.object(exits, "waiting_for_owner", return_value=[]):
				with self.assertRaisesRegex(frappe.PermissionError, "primary owner"):
					exits.owner_decide(out["pending"], "Approve")  # somebody who is not the owner
			with patch.object(exits, "waiting_for_owner", return_value=[{"name": out["pending"]}]), patch.object(exits, "_tell_owner_issued") as told_issued:
				self.assertEqual(exits.owner_decide(out["pending"], "Approve"), "Applied")
			self.assertTrue(told_issued.called)
		cert = frappe.get_doc("Exit Certificate", frappe.db.get_value("Lease Move Out", name, "certificate"))
		self.assertEqual((cert.status, frappe.db.get_value("Approval Request", out["pending"], "decided_as")), ("Issued with a balance", "Primary owner"))

	def test_the_owner_may_reject_but_must_say_why(self):
		name = self.moved(owe=True)
		with patch.object(exits, "rental_business", return_value=True), patch.object(exits, "_tell_owner_to_decide"):
			out = exits.settle_and_certify(name, "Deposit applied", issue_with_balance=1, reason="The owner agreed")
			with patch.object(exits, "waiting_for_owner", return_value=[{"name": out["pending"]}]):
				with self.assertRaises(frappe.ValidationError):
					exits.owner_decide(out["pending"], "Reject", "")
				self.assertEqual(exits.owner_decide(out["pending"], "Reject", "I want the rent first"), "Rejected")
		self.assertFalse(frappe.db.get_value("Lease Move Out", name, "certificate"))

	def test_a_certificate_is_issued_only_once_and_only_after_settlement(self):
		name = self.moved()
		with self.assertRaises(frappe.ValidationError):
			exits.issue_certificate(name)
		exits.settle_and_certify(name, "Deposit refunded")
		with self.assertRaises(frappe.ValidationError):
			exits.issue_certificate(name)


class TestThePublicPage(MoveBase):
	def setUp(self):
		super().setUp()
		p = patch.object(frappe, "sendmail")
		p.start()
		self.addCleanup(p.stop)
		name = moveout.record(self.doc.name, today())
		self.cert = frappe.get_doc("Exit Certificate", exits.settle_and_certify(name, "Deposit refunded")["certificate"])

	def test_the_page_confirms_the_certificate_with_no_amounts(self):
		page = exits.verify(self.cert.check_code)
		self.assertTrue(page["genuine"])
		self.assertEqual(page["number"], self.cert.name)
		self.assertEqual(set(page), {"ok", "genuine", "number", "renter", "unit", "from", "to", "moved_out"})  # nothing about money

	def test_a_wrong_code_and_a_withdrawn_certificate_are_not_confirmed(self):
		self.assertEqual(exits.verify("nonsense"), {"ok": False})
		self.assertEqual(exits.verify(None), {"ok": False})
		with self.assertRaises(frappe.ValidationError):
			exits.withdraw(self.cert.name, "x")
		exits.withdraw(self.cert.name, "Issued by mistake")
		self.assertEqual(exits.verify(self.cert.check_code), {"ok": True, "genuine": False})

	def test_the_pdf_carries_a_qr_code_and_the_link(self):
		html = exits.certificate_html(self.cert, exits.check_link(self.cert.check_code))
		self.assertIn("data:image/png;base64,", html)
		self.assertIn("/exit-check/" + self.cert.check_code, html)
