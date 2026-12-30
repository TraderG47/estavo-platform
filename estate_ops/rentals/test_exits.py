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

	def test_issuing_with_the_balance_needs_a_reason_and_marks_the_certificate(self):
		name = self.moved(owe=True)
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			exits.settle_and_certify(name, "Deposit applied", issue_with_balance=1, reason="")
		self.assertEqual(frappe.db.get_value("Lease Move Out", name, "status"), "Recorded")  # nothing was settled by the refused call
		out = exits.settle_and_certify(name, "Deposit applied", issue_with_balance=1, reason="The renter is emigrating; the landlord agreed to pursue the balance")
		cert = frappe.get_doc("Exit Certificate", out["certificate"])
		self.assertEqual((cert.status, cert.balance_amount), ("Issued with a balance", 150000.0))
		self.assertIn("Outstanding balance", exits.certificate_html(cert, "https://x/exit-check/y"))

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
