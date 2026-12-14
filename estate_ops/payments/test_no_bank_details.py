"""Every payment goes through the platform, so no message and no page states the estate's bank account."""

import pathlib

import frappe

from estate_ops.payments.test_payments import Base
from estate_ops.portal import accounts, pages
from estate_ops.whatsapp import commands

NUMBER = "9912345678"


class TestNoBankDetails(Base):
	def setUp(self):
		super().setUp()
		bank = frappe.db.get_value("Bank", "Test Bank NB") or frappe.get_doc({"doctype": "Bank", "bank_name": "Test Bank NB"}).insert(ignore_permissions=True).name
		account = frappe.db.get_value("Account", {"company": self.company, "account_type": "Bank", "is_group": 0}) or frappe.db.get_value(
			"Account", {"company": self.company, "account_type": "Cash", "is_group": 0})
		frappe.get_doc({"doctype": "Bank Account", "account_name": f"Estate {frappe.generate_hash(length=5)}", "bank": bank,
			"company": self.company, "is_company_account": 1, "account": account, "bank_account_no": NUMBER}).insert(ignore_permissions=True)
		self.bill(1, amount=5000)

	def replies(self, *words):
		return "\n".join(str(p) for word in words for p in commands.dispatch(self.contact.name, self.customer.name, word)[1] if isinstance(p, str))

	def test_pay_and_balance_give_the_amount_and_the_link_only(self):
		reply = self.replies("PAY")
		self.assertIn("Amount due: ₦5,000", reply)
		self.assertIn("/p/", reply)
		self.assertIn("You can pay by bank transfer from that page.", reply)
		for text in (reply, self.replies("BALANCE")):
			for secret in (NUMBER, "Test Bank NB", "Customer ID", "payment reference", "Account Number"):
				self.assertNotIn(secret, text)

	def test_the_pay_page_never_offers_the_estate_account(self):
		self.assertEqual(accounts.payment_instructions(self.customer.name)["type"], "none")
		html = frappe.render_template("templates/includes/estate_pay_screen.html", {**pages.pay_screen(self.customer.name), "gateway": None})
		self.assertIn("Please contact the estate office", html)
		self.assertNotIn(NUMBER, html)
		self.assertNotIn("payment reference", html)

	def test_a_dedicated_account_shows_on_the_page_and_not_in_messages(self):
		frappe.db.set_value("Customer", self.customer.name, {"virtual_account_number": "8800000001", "virtual_account_bank": "Own Bank", "virtual_account_name": "Own"})
		html = frappe.render_template("templates/includes/estate_pay_screen.html", {**pages.pay_screen(self.customer.name), "gateway": None})
		self.assertIn("8800000001", html)
		for reply in (self.replies("PAY"), self.replies("BALANCE")):
			self.assertNotIn("8800000001", reply)

	def test_nothing_reads_the_estate_account_number_for_a_resident(self):
		root = pathlib.Path(frappe.get_app_path("estate_ops"))
		readers = [p.relative_to(root).as_posix() for kind in ("*.py", "*.html") for p in root.rglob(kind)
			if "bank_account_no" in p.read_text() and not p.name.startswith("test_") and p.name != "hooks.py"]
		self.assertEqual(readers, [])
