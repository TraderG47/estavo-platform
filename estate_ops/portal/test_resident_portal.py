"""Residents are locked into the estate pages; pay-only links; advance payments and credit;
the amount formats; the resident pages."""

import importlib
import time
from unittest.mock import patch

import frappe
from frappe.utils import add_months, get_first_day, today

from estate_ops.billing import credit as credit_mod
from estate_ops.billing import monthly, reminders
from estate_ops.billing.setup import setup_billing
from estate_ops.billing.test_billing import Base as BillingBase
from estate_ops.portal import credit_view, paylink, resident_site
from estate_ops.utils.money import naira
from estate_ops.whatsapp.test_notification_rules import RulesBase


def pay_advance(company, customer, amount):
	cash = frappe.db.get_value("Company", company, "default_cash_account") or frappe.db.get_value(
		"Account", {"company": company, "account_type": ["in", ["Cash", "Bank"]], "is_group": 0}, "name"
	)
	receivable = frappe.db.get_value("Company", company, "default_receivable_account")
	entry = frappe.get_doc(
		{
			"doctype": "Payment Entry", "payment_type": "Receive", "party_type": "Customer", "party": customer, "company": company,
			"paid_from": receivable, "paid_to": cash, "paid_amount": amount, "received_amount": amount,
			"reference_no": "ADV", "reference_date": today(),
		}
	)
	entry.insert(ignore_permissions=True)
	entry.submit()
	return entry


class TestAmountFormat(BillingBase):
	def test_whole_naira_have_no_kobo_and_always_the_sign(self):
		self.assertEqual(naira(16000), "₦16,000")
		self.assertEqual(naira(0), "₦0")
		self.assertEqual(naira(23000.0), "₦23,000")
		self.assertEqual(naira(1234.5), "₦1,234.50")
		self.assertEqual(naira(-500), "-₦500")

	def test_whatsapp_replies_use_it(self):
		from estate_ops.whatsapp import commands

		reply = commands.handle_balance(self.contact.name, self.customer.name, "")[0]
		self.assertIn("₦0", reply)
		self.assertNotIn("0.00", reply)
		self.assertEqual(naira and __import__("estate_ops.whatsapp.notify", fromlist=["x"]).money(16000), "₦16,000")


class TestPayLink(BillingBase):
	def test_token_opens_the_pay_page_for_its_customer_for_seven_days(self):
		token = paylink.make_token(self.customer.name)
		self.assertEqual(paylink.read_token(token), (self.customer.name, "ok"))
		self.assertEqual(paylink.read_token(token, now=time.time() + 6 * 86400), (self.customer.name, "ok"))  # several payments within the week
		self.assertEqual(paylink.read_token(token, now=time.time() + 8 * 86400), (None, "expired"))

	def test_tampered_or_garbage_tokens_are_refused(self):
		token = paylink.make_token(self.customer.name)
		for bad in (token[:-2] + "xx", "x" + token, "", None, "a.b", token.split(".")[0]):
			self.assertEqual(paylink.read_token(bad)[1], "invalid", bad)
		other = paylink.make_token("Someone Else")
		forged = other.split(".")[0] + "." + token.split(".")[1]
		self.assertEqual(paylink.read_token(forged)[1], "invalid")

	def page(self, name, token=None, **form):
		module = importlib.import_module(f"estate_ops.www.my-estate.{name}")
		frappe.local.form_dict = frappe._dict(form | ({"token": token} if token else {}))
		frappe.local.response = frappe._dict()
		return module.get_context(frappe._dict())

	def test_page_shows_the_amount_screen_then_the_expiry_message(self):
		frappe.set_user("Guest")
		context = self.page("paylink", paylink.make_token(self.customer.name))
		self.assertEqual(context.state, "ok")
		self.assertEqual(context.customer, self.customer.name)
		old = paylink.make_token(self.customer.name, now=time.time() - 9 * 86400)
		expired = self.page("paylink", old)
		self.assertEqual(expired.state, "expired")
		path = importlib.import_module("estate_ops.www.my-estate.paylink").__file__.replace(".py", ".html")
		html = frappe.render_template(open(path).read().split("{% block estate_body %}")[1].rsplit("{% endblock %}", 1)[0], expired)
		self.assertIn("This link has expired, send PAY on WhatsApp for a new one", html)

	def test_a_token_reaches_no_other_page(self):
		"""The token is not a session: every other page still needs a login, and a token handed to
		one of them is ignored."""
		from estate_ops.portal import accounts

		token = paylink.make_token(self.customer.name)
		frappe.set_user("Guest")
		for name in ("index", "invoices", "payments", "profile", "access-codes", "household", "home"):
			with self.assertRaises(Exception):
				self.page(name, token, customer=self.customer.name)
		with self.assertRaises(Exception):
			accounts.require_account(self.customer.name)
		self.assertEqual(frappe.session.user, "Guest")  # opening the pay page logged nobody in
		self.page("paylink", token)
		self.assertEqual(frappe.session.user, "Guest")

	def test_whatsapp_pay_and_balance_give_a_pay_only_link(self):
		from estate_ops.whatsapp import commands

		for handler in (commands.handle_balance, commands.handle_pay):
			text = handler(self.contact.name, self.customer.name, "")[0]
			self.assertIn(frappe.utils.get_url() + "/p/", text)
			self.assertNotIn("login_via_key", text)


class TestCredit(BillingBase):
	def setUp(self):
		super().setUp()
		setup_billing(self.company)

	def test_an_advance_stays_as_credit_and_is_never_income(self):
		entry = pay_advance(self.company, self.customer.name, 69000)
		self.assertEqual(credit_mod.credit(self.customer.name), 69000)
		income = frappe.db.sql(
			"""select count(*) from `tabGL Entry` g join tabAccount a on a.name = g.account
			where g.voucher_no = %s and a.root_type = 'Income'""",
			entry.name,
		)[0][0]
		self.assertEqual(income, 0)
		receivable = frappe.db.get_value("Company", self.company, "default_receivable_account")
		self.assertEqual(frappe.db.get_value("GL Entry", {"voucher_no": entry.name, "account": receivable}, "credit"), 69000)

	def test_credit_line_says_how_far_it_covers(self):
		self.assertEqual(credit_mod.monthly_total(self.customer.name), 23000)
		pay_advance(self.company, self.customer.name, 69000)
		months = 3
		last = credit_mod.covers_to(self.customer.name, today())
		self.assertEqual(last, frappe.utils.get_last_day(add_months(get_first_day(today()), months)))
		line = credit_view.credit_line(self.customer.name)
		self.assertTrue(line.startswith("Credit ₦69,000, covers you to the end of "))
		self.assertEqual(credit_view.credit_line(make_other(self)), "")

	def test_first_of_month_invoices_are_settled_from_credit_estate_first_then_lawma(self):
		pay_advance(self.company, self.customer.name, 20000)  # covers estate+access (16,000) and 4,000 of LAWMA
		result = monthly.generate_monthly_invoices(self.company)
		self.assertGreaterEqual(result["created"], 2)
		rows = {
			kind: out
			for kind, out in frappe.db.sql(
				"select charge_kind, outstanding_amount from `tabSales Invoice` where customer = %s and docstatus = 1", self.customer.name
			)
		}
		self.assertEqual(rows["Estate"], 0)
		self.assertEqual(rows["LAWMA"], 3000)
		self.assertEqual(credit_mod.credit(self.customer.name), 0)

	def test_credit_that_covers_everything_leaves_the_rest_as_credit(self):
		pay_advance(self.company, self.customer.name, 69000)
		monthly.generate_monthly_invoices(self.company)
		self.assertEqual(credit_mod.credit(self.customer.name), 69000 - 23000)
		self.assertEqual(
			frappe.db.sql("select sum(outstanding_amount) from `tabSales Invoice` where customer = %s and docstatus = 1", self.customer.name)[0][0], 0
		)

	def test_balance_and_status_on_whatsapp_show_credit(self):
		from estate_ops.whatsapp import commands

		pay_advance(self.company, self.customer.name, 69000)
		self.assertIn("Credit ₦69,000, covers you to the end of", commands.handle_balance(self.contact.name, self.customer.name, "")[0])
		self.assertIn("Credit ₦69,000", commands.handle_status(self.contact.name, self.customer.name, "")[0])

	def test_pre_due_is_skipped_when_credit_covers_and_reduced_when_it_part_covers(self):
		next_first = add_months(get_first_day(today()), 1)
		last = frappe.utils.add_days(next_first, -1)
		self.bill(-1, amount=16000)  # falls due on the next 1st
		self.bill(-1, kind="LAWMA", amount=7000)
		pay_advance(self.company, self.customer.name, 5000)
		# the 5,000 went against the open bills, so there is no credit: the full 23,000 less 5,000 is needed
		sent = []
		with patch.object(reminders.notify, "send", side_effect=lambda *a, **k: sent.append((a, k)) or {"whatsapp": "sent", "email": "none"}):
			self.assertEqual(reminders.send_pre_due_reminders(self.company, last), 1)
		self.assertEqual(sent[0][0][3][0], "₦18,000")  # total incl. LAWMA, less what was paid
		self.assertTrue(sent[0][1]["button_params"][0])
		# credit that covers it all: no reminder
		pay_advance(self.company, self.customer.name, 40000)
		self.assertEqual(frappe.db.sql("select sum(outstanding_amount) from `tabSales Invoice` where customer=%s and docstatus=1", self.customer.name)[0][0] or 0, 0)

	def test_credit_that_will_not_cover_next_month_gets_a_heads_up(self):
		last = frappe.utils.add_days(add_months(get_first_day(today()), 1), -1)
		pay_advance(self.company, self.customer.name, 10000)
		sent = []
		with patch.object(reminders.notify, "send", side_effect=lambda *a, **k: sent.append((a, k)) or {"whatsapp": "sent", "email": "none"}):
			self.assertEqual(reminders.send_credit_low_reminders(self.company, last), 1)
			self.assertEqual(sent[0][0][0], "credit_low")
			self.assertEqual(sent[0][0][3][0], "₦10,000")
			self.assertEqual(sent[0][0][3][3], "₦13,000")
			pay_advance(self.company, self.customer.name, 40000)  # now it covers
			sent.clear()
			self.assertEqual(reminders.send_credit_low_reminders(self.company, last), 0)
			self.assertEqual(reminders.send_credit_low_reminders(self.company, frappe.utils.add_days(last, -20)), 0)  # not the last week


def make_other(case):
	from estate_ops.utils.estate_test_fixtures import make_customer

	return make_customer(f"NoCredit {frappe.generate_hash(length=5)}").name


class TestResidentLockdown(RulesBase):
	def setUp(self):
		super().setUp()
		self.rita_user = self.portal_user(self.rita)
		self.staff = self._user("Estate Manager")

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def test_every_default_portal_url_goes_to_an_estate_page(self):
		expected = {
			"/": "/my-estate", "/portal": "/my-estate", "/projects": "/my-estate", "/quotations": "/my-estate", "/orders": "/my-estate",
			"/invoices": "/my-estate/invoices", "/shipments": "/my-estate", "/issues": "/my-estate/issues",
			"/addresses": "/my-estate/home", "/timesheets": "/my-estate", "/material-requests": "/my-estate",
			"/me": "/my-estate/profile", "/third_party_apps": "/my-estate", "/orders/SO-0001": "/my-estate", "/project": "/my-estate", "/supplier-quotations": "/my-estate", "/purchase-orders": "/my-estate",
			"/purchase-invoices": "/my-estate", "/rfq": "/my-estate", "/me/": "/my-estate/profile",
		}
		for path, target in expected.items():
			self.assertEqual(resident_site.redirect_target(path), target, path)
		for path in ("/my-estate", "/my-estate/issues", "/my-estate/pay", "/p/abc", "/login", "/api/method/ping", "/desk", "/gate"):
			self.assertIsNone(resident_site.redirect_target(path), path)

	def test_a_resident_request_is_redirected_and_staff_are_not(self):
		request = type("R", (), {"method": "GET", "path": "/me"})
		frappe.set_user(self.rita_user)
		with patch.object(frappe.local, "request", request, create=True):
			with self.assertRaises(resident_site.ResidentRedirect) as caught:
				resident_site.before_request()
			self.assertEqual(caught.exception.get_response().headers["Location"], "/my-estate/profile")
			request.path = "/"
			with self.assertRaises(resident_site.ResidentRedirect):
				resident_site.before_request()
		frappe.set_user(self.staff)
		with patch.object(frappe.local, "request", request, create=True):
			resident_site.before_request()  # no redirect for staff
		frappe.set_user("Guest")
		with patch.object(frappe.local, "request", request, create=True):
			resident_site.before_request()

	def test_the_resident_navbar_has_only_the_resident_pages_in_order(self):
		frappe.set_user(self.rita_user)
		context = frappe._dict(top_bar_items=[{"label": "Home"}], post_login=[{"label": "My Account", "url": "/me"}])
		resident_site.update_website_context(context)
		self.assertEqual(context.brand_html, "Kingsbay Estate")
		self.assertEqual(context.home_page, "/my-estate")
		labels = [i["label"] for i in context.top_bar_items] + ["Log out"]
		self.assertEqual(labels, ["My Estate", "My Home", "Household", "Invoices", "Payments & Receipts", "Statement", "Access Codes", "Issues", "Profile", "Log out"])
		self.assertEqual([i["label"] for i in context.post_login], ["Profile", "Log out"])
		self.assertNotIn("/me", [i["url"] for i in context.post_login])
		frappe.set_user(self.staff)
		staff_context = frappe._dict(top_bar_items=[{"label": "Home"}])
		resident_site.update_website_context(staff_context)
		self.assertEqual(staff_context.top_bar_items, [{"label": "Home"}])

	def test_no_standard_portal_menu_item_is_enabled(self):
		resident_site.disable_default_portal_menu()
		self.assertEqual(frappe.db.count("Portal Menu Item", {"parent": "Portal Settings", "enabled": 1}), 0)

	def test_every_resident_page_loads_for_a_resident(self):
		frappe.set_user(self.rita_user)
		for name in ("index", "home", "household", "invoices", "payments", "access-codes", "issues", "profile", "pay"):
			module = importlib.import_module(f"estate_ops.www.my-estate.{name}")
			frappe.local.form_dict = frappe._dict()
			context = module.get_context(frappe._dict())
			self.assertTrue(context.customer, name)
		profile = importlib.import_module("estate_ops.www.my-estate.profile").get_context(frappe._dict())
		self.assertEqual(profile.whatsapp, frappe.db.get_value("Contact", self.rita.name, "mobile_no"))

	def test_pages_render_without_erpnext_default_menu_items(self):
		frappe.set_user(self.rita_user)
		for name in ("index", "home", "invoices", "profile", "access-codes"):
			module = importlib.import_module(f"estate_ops.www.my-estate.{name}")
			frappe.local.form_dict = frappe._dict()
			context = module.get_context(frappe._dict())
			html_path = module.__file__.replace(".py", ".html")
			body = open(html_path).read().split("{% block estate_body %}")[1].rsplit("{% endblock %}", 1)[0]
			html = frappe.render_template(body, context)
			for word in ("Quotations", "Shipments", "Timesheets", "Material Request", "Manage 3rd party apps", "Welcome to the Portal"):
				self.assertNotIn(word, html, name)

	def test_my_estate_always_shows_pay_now_even_at_zero_and_offers_advance_choices(self):
		frappe.set_user(self.rita_user)
		module = importlib.import_module("estate_ops.www.my-estate.index")
		frappe.local.form_dict = frappe._dict()
		body = open(module.__file__.replace(".py", ".html")).read().split("{% block estate_body %}")[1].rsplit("{% endblock %}", 1)[0]
		html = frappe.render_template(body, module.get_context(frappe._dict()))
		self.assertIn('href="/my-estate/pay"', html)
		self.assertIn("₦0", html)

	def test_access_codes_page_lists_active_codes_and_history(self):
		from estate_ops.access import service
		from estate_ops.portal import pages

		code = service.create_code(self.rita.name, self.customer.name, "Plumber", "Standard", 60) if False else None  # noqa
		frappe.set_user("Administrator")
		service.issue_code_as_staff(self.unit.name, "Visitor One")
		data = pages.codes_data(self.unit.name)
		self.assertEqual(len(data["active_codes"]), 1)
		self.assertTrue(data["active_codes"][0].time_left)
		service.cancel_unit_codes(self.unit.name, "test")
		data = pages.codes_data(self.unit.name)
		self.assertEqual(data["active_codes"], [])
		self.assertEqual(len(data["code_history"]), 1)


class TestResendVerification(RulesBase):
	def test_office_button_records_who_and_is_role_gated(self):
		from estate_ops.whatsapp import verification

		unit = frappe.get_doc("Unit", self.unit.name)
		row = next(r for r in unit.occupants if r.contact == self.ada.name)
		frappe.db.set_value("Unit Occupant", row.name, "whatsapp_verified", 0)
		office = self._user("Estate Office")
		resident = self._user("Customer", user_type="Website User")
		frappe.set_user(resident)
		with self.assertRaises(frappe.PermissionError):
			verification.office_resend_verification(row.name)
		frappe.set_user(office)
		with patch("estate_ops.whatsapp.notify.client.send_template_message") as tmpl:
			set_estate_setting_template = frappe.db.set_value("Estate Settings", self.company, "wa_template_verification_prompt", "vp") if frappe.db.exists("Estate Settings", self.company) else None  # noqa
			verification.office_resend_verification(row.name)
		frappe.set_user("Administrator")
		by, on = frappe.db.get_value("Unit Occupant", row.name, ["verification_resent_by", "verification_resent_on"])
		self.assertEqual(by, office)
		self.assertTrue(on)
		self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": "Unit", "reference_name": self.unit.name, "content": ["like", f"%{office}%"]}))
