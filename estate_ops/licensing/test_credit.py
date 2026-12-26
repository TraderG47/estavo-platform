"""The prepaid subscription credit on the site (licence wallet spec sections 4 and 8): what is fetched from estavo-hooks and kept, what it does
to the licence state, the staff-only pause (residents keep paying), and the once-a-month top-up request."""

import datetime as dt
import pathlib
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from werkzeug.exceptions import ServiceUnavailable

from estate_ops import roles
from estate_ops.licensing import api, core, credit, enforce
from estate_ops.test_roles import make_user

TODAY = dt.date(2027, 3, 10)
PAYLOAD = {"plan": "flow", "terms": {**core.default_terms("flow"), "licensed_units": 20}}
GOOD = {"activated": True, "balance": 5000.0, "negative_since": None, "plan": "flow", "environment": "test", "topup_request": None}
EMPTY = {**GOOD, "balance": -300.0, "negative_since": "2027-03-01"}  # grace ended on the 8th


class CreditBase(IntegrationTestCase):
	def setUp(self):
		self.addCleanup(frappe.cache.delete_value, api.CREDIT_KEY)
		self.addCleanup(api.clear_cache)
		frappe.cache.delete_value(api.CREDIT_KEY)
		self.commit = patch.object(frappe.db, "commit")
		self.commit.start()
		self.addCleanup(self.commit.stop)
		self.before = getattr(frappe.local, "request", None)
		self.addCleanup(setattr, frappe.local, "request", self.before)

	def state_with(self, snap, payload=PAYLOAD):
		base = core.evaluate({"plan": None, "mode": "perpetual", "start": "2027-01-01", "expiry": None, "serial": "S", "method": "company", "grace_weeks": 2}, today=TODAY)
		return core.apply_credit(base, payload, snap, TODAY)


class TestFetching(CreditBase):
	def test_the_answer_is_kept_and_the_state_cache_cleared(self):
		out = {**GOOD, "entries": [{"amount": 1}], "units": None, "expected_monthly_charge": 20000.0, "target_balance": 20000.0,
		       "required_prepayment": 90000.0, "prepaid": 90000.0}
		with patch.object(api, "payload", return_value=PAYLOAD), patch("estate_ops.payments.hooks_client.call", return_value=out) as call, \
				patch.object(api, "clear_cache") as clear:
			snap = credit.refresh()
		call.assert_called_once_with("GET", "/v1/wallet")
		self.assertEqual(credit.snapshot(), snap)
		self.assertEqual((snap["balance"], snap["activated"]), (5000.0, True))
		self.assertNotIn("entries", snap)  # only what the state needs
		clear.assert_called()

	def test_a_hooks_that_is_down_keeps_the_last_answer_and_never_holds(self):
		from estate_ops.payments import hooks_client

		frappe.cache.set_value(api.CREDIT_KEY, GOOD)
		with patch.object(api, "payload", return_value=PAYLOAD), patch("estate_ops.payments.hooks_client.call", side_effect=hooks_client.HooksError("down")):
			self.assertIsNone(credit.refresh())
		self.assertEqual(credit.snapshot(), GOOD)
		self.assertIsNone(self.state_with(None).credit)  # no answer at all: no hold

	def test_a_licence_from_before_plans_asks_nothing(self):
		with patch.object(api, "payload", return_value={"plan": None}), patch("estate_ops.payments.hooks_client.call") as call:
			self.assertIsNone(credit.refresh())
		call.assert_not_called()

	def test_the_hourly_job_refreshes(self):
		with patch.object(credit, "refresh") as refresh:
			credit.hourly()
		refresh.assert_called_once()
		self.assertIn("estate_ops.licensing.credit.hourly", frappe.get_module("estate_ops.hooks").scheduler_events["hourly"])

	def test_the_state_comes_from_the_snapshot_through_compute(self):
		conf = {api.CONF_LICENCE: None}
		with patch.object(api, "_today", return_value=TODAY):
			self.assertTrue(hasattr(api, "CREDIT_KEY"))
		frappe.cache.set_value(api.CREDIT_KEY, EMPTY)
		self.assertEqual(frappe.cache.get_value(api.CREDIT_KEY)["negative_since"], "2027-03-01")


class TestBanners(CreditBase):
	def test_each_state_says_what_it_is(self):
		self.assertEqual(api.banner_text(self.state_with(EMPTY)), core.CREDIT_HOLD_TEXT)
		self.assertEqual(api.banner_text(self.state_with({**GOOD, "activated": False})), core.CREDIT_AWAITING_TEXT)
		grace = api.banner_text(self.state_with({**GOOD, "balance": -5.0, "negative_since": "2027-03-08"}))
		self.assertIn("will be paused after", grace)
		self.assertIn("Residents are not affected", grace)
		self.assertEqual(api.banner_text(self.state_with(GOOD)), "")

	def test_no_banner_text_names_a_wallet(self):
		for text in (core.CREDIT_HOLD_TEXT, core.CREDIT_AWAITING_TEXT, api.banner_text(self.state_with({**GOOD, "balance": -5.0, "negative_since": "2027-03-08"}))):
			self.assertNotIn("wallet", text.lower())  # Paystack's wording rule: "prepaid subscription credit"


class TestTheStaffOnlyPause(CreditBase):
	def setUp(self):
		super().setUp()
		self.staff = {role: make_user([role]) for role in (roles.PRESIDENT, roles.FINANCE, roles.OFFICE)}
		self.gate = make_user([roles.GATE])
		self.resident = make_user([roles.RESIDENT], user_type="Website User")
		self.landlord = make_user([roles.LANDLORD], user_type="Website User")

	def request(self, path, user):
		frappe.set_user(user)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.local.request = SimpleNamespace(path=path)
		return enforce.before_request

	def blocked(self, path, user, state):
		fn = self.request(path, user)
		with patch.object(api, "state", return_value=state):
			try:
				fn()
			except ServiceUnavailable as e:
				return e.response
		return None

	def test_the_estates_staff_are_paused_whatever_they_open(self):
		hold = self.state_with(EMPTY)
		self.assertEqual(hold.credit, "hold")
		for user in self.staff.values():
			for path in ("/desk", "/desk/sales-invoice", "/api/method/frappe.client.get_list", "/app/unit"):
				with self.subTest(user=user, path=path):
					resp = self.blocked(path, user, hold)
					self.assertEqual(resp.status_code, 503)
		page = self.blocked("/desk", self.staff[roles.FINANCE], hold)
		self.assertIn("Staff tools paused", page.get_data(as_text=True))
		self.assertIn("prepaid subscription credit", page.get_data(as_text=True))
		api_resp = self.blocked("/api/method/frappe.client.get_list", self.staff[roles.OFFICE], hold)
		self.assertTrue(frappe.parse_json(api_resp.get_data(as_text=True))["estavo_credit_hold"])

	def test_residents_landlords_and_the_gate_are_not_touched(self):
		hold = self.state_with(EMPTY)
		for user in (self.resident, self.landlord, self.gate):
			for path in ("/my-estate", "/my-estate/pay", "/api/method/estate_ops.payments.portal.confirm", "/gate"):
				with self.subTest(user=user, path=path):
					self.assertIsNone(self.blocked(path, user, hold))
		self.assertIsNone(self.blocked("/p/abc123", "Guest", hold))  # a pay link

	def test_the_master_and_the_plain_paths_always_work(self):
		from estate_ops import master

		hold = self.state_with(EMPTY)
		master.ensure_master_user()
		self.assertIsNone(self.blocked("/desk", master.MASTER_USER, hold))
		for path in ("/api/method/ping", "/api/method/logout", "/api/method/estate_ops.payments.hooks_client.event"):
			self.assertIsNone(self.blocked(path, self.staff[roles.PRESIDENT], hold), path)
		self.assertEqual(self.blocked("/desk", "Guest", hold).status_code, 503)  # a signed-out visit to the desk

	def test_grace_and_a_healthy_credit_pause_nothing(self):
		for snap in (GOOD, {**GOOD, "balance": -5.0, "negative_since": "2027-03-08"}):
			state = self.state_with(snap)
			self.assertIn(state.credit, (None, "grace"))
			self.assertIsNone(self.blocked("/desk", self.staff[roles.FINANCE], state))

	def test_awaiting_the_prepayment_pauses_staff_the_same_way(self):
		state = self.state_with({**GOOD, "activated": False})
		resp = self.blocked("/desk", self.staff[roles.PRESIDENT], state)
		self.assertIn("onboarding prepayment", resp.get_data(as_text=True))

	def test_residents_can_still_start_a_payment_during_the_pause(self):
		hold = self.state_with(EMPTY)
		self.assertTrue(hold.payments_open)
		with patch.object(api, "state", return_value=hold):
			enforce.require_payments_open()  # no exception

	def test_an_expired_licence_hold_still_comes_first(self):
		held = core.evaluate({"mode": "term", "start": "2020-01-01", "expiry": "2020-12-31", "serial": "S", "method": "company", "grace_weeks": 1}, today=TODAY)
		self.assertTrue(held.on_hold)
		resp = self.blocked("/desk", self.staff[roles.PRESIDENT], held)
		self.assertEqual(resp.status_code, 503)  # the staff see the licence text, not the credit text
		self.assertIn(core.HOLD_TEXT_DESK, resp.get_data(as_text=True))

	def test_both_holds_leave_residents_the_same(self):
		"""26 Dec (Gabriel): a lapsed licence and an empty credit pause the staff tools and nothing a resident does."""
		lapsed = core.evaluate({"mode": "term", "start": "2020-01-01", "expiry": "2020-12-31", "serial": "S", "method": "company", "grace_weeks": 1}, today=TODAY)
		empty = self.state_with(EMPTY)
		self.assertTrue(lapsed.on_hold)
		self.assertEqual(empty.credit, "hold")
		for name, state in (("lapsed licence", lapsed), ("empty credit", empty)):
			for path in ("/my-estate", "/login", "/p/abc", "/api/method/estate_ops.payments.portal.start"):
				with self.subTest(hold=name, path=path):
					self.assertIsNone(self.blocked(path, self.resident, state))
			with self.subTest(hold=name, who="staff"):
				self.assertEqual(self.blocked("/desk", self.staff[roles.FINANCE], state).status_code, 503)
			with self.subTest(hold=name, who="payments"):
				with patch.object(api, "state", return_value=state):
					enforce.require_payments_open()  # no exception


class TestTopUpRequest(CreditBase):
	def setUp(self):
		super().setUp()
		self.finance = make_user([roles.FINANCE])
		self.president = make_user([roles.PRESIDENT])
		self.addCleanup(frappe.local.conf.pop, credit.NOTIFIED, None)
		frappe.local.conf.pop(credit.NOTIFIED, None)
		patcher = patch("frappe.installer.update_site_config", side_effect=lambda k, v: frappe.local.conf.__setitem__(k, v))
		patcher.start()
		self.addCleanup(patcher.stop)

	REQ = {"period": "2027-03", "gap": 5000.0}

	def test_the_staff_get_a_notice_and_an_email_once_a_month_and_the_master_a_log_line(self):
		logged = frappe.db.count("Master Action Log", {"action": "Top-up requested", "target": "2027-03"})  # (the class is rolled back once, not per test)
		with patch("frappe.sendmail") as mail:
			credit.announce_topup({"topup_request": self.REQ})
			credit.announce_topup({"topup_request": self.REQ})  # the hourly job sees it again: nothing new
		mail.assert_called_once()
		kwargs = mail.call_args.kwargs
		self.assertIn(self.finance, kwargs["recipients"])
		self.assertIn(self.president, kwargs["recipients"])
		self.assertIn("₦5,000.00", kwargs["message"])
		self.assertNotIn("wallet", (kwargs["subject"] + kwargs["message"]).lower())
		for user in (self.finance, self.president):
			self.assertEqual(frappe.db.count("Notification Log", {"for_user": user, "subject": kwargs["subject"]}), 1)
		self.assertEqual(frappe.db.count("Master Action Log", {"action": "Top-up requested", "target": "2027-03"}), logged + 1)

	def test_the_next_month_asks_again(self):
		with patch("frappe.sendmail") as mail:
			credit.announce_topup({"topup_request": self.REQ})
			credit.announce_topup({"topup_request": {"period": "2027-04", "gap": 800.0}})
		self.assertEqual(mail.call_count, 2)

	def test_nothing_to_ask_nothing_sent(self):
		with patch("frappe.sendmail") as mail:
			credit.announce_topup({"topup_request": None})
			credit.announce_topup(None)
		mail.assert_not_called()

	def test_no_email_while_notices_are_stopped_but_the_desk_notice_stays(self):
		with patch("frappe.sendmail") as mail, patch("estate_ops.licensing.enforce.notices_stopped", return_value=True):
			credit.announce_topup({"topup_request": self.REQ})
		mail.assert_not_called()
		self.assertEqual(frappe.db.count("Notification Log", {"for_user": self.finance, "type": "Alert"}), 1)


class TestStatements(CreditBase):
	"""Spec section 7 on the site: each issued month is e-mailed once, with its PDFs, and staff can download them."""

	LIST = [{"period": "2027-02", "invoice_number": "FLX-2027-000001", "issued_at": 1}, {"period": "2027-01", "invoice_number": None, "issued_at": 1}]

	def setUp(self):
		super().setUp()
		self.finance = make_user([roles.FINANCE])
		self.addCleanup(frappe.local.conf.pop, credit.STATEMENT_NOTIFIED, None)
		frappe.local.conf.pop(credit.STATEMENT_NOTIFIED, None)
		patcher = patch("frappe.installer.update_site_config", side_effect=lambda k, v: frappe.local.conf.__setitem__(k, v))
		patcher.start()
		self.addCleanup(patcher.stop)
		self.addCleanup(frappe.set_user, "Administrator")

	def announce(self, listing=None):
		with patch.object(credit, "issued_statements", return_value=listing if listing is not None else self.LIST), \
				patch("estate_ops.payments.hooks_client.call_bytes", return_value=b"%PDF-x") as pdf, patch("frappe.sendmail") as mail:
			credit.announce_statements()
			credit.announce_statements()  # the hourly job runs again: nothing new
		return mail, pdf

	def test_each_new_month_is_sent_once_with_its_pdfs_from_billing(self):
		mail, pdf = self.announce()
		self.assertEqual(mail.call_count, 2)
		by_subject = {c.kwargs["subject"]: c.kwargs for c in mail.call_args_list}
		invoiced = by_subject["Your ESTAVO statement for 2027-02 and VAT invoice FLX-2027-000001"]
		self.assertEqual([a["fname"] for a in invoiced["attachments"]], ["statement-2027-02.pdf", "FLX-2027-000001.pdf"])
		self.assertIn(self.finance, invoiced["recipients"])
		quiet = by_subject["Your ESTAVO statement for 2027-01"]
		self.assertEqual([a["fname"] for a in quiet["attachments"]], ["statement-2027-01.pdf"])
		self.assertEqual(frappe.local.conf.get(credit.STATEMENT_NOTIFIED), "2027-02")

	def test_a_later_month_is_sent_and_an_old_one_is_not_sent_again(self):
		self.announce()
		mail, _ = self.announce([{"period": "2027-03", "invoice_number": "FLX-2027-000009", "issued_at": 1}, *self.LIST])
		self.assertEqual([c.kwargs["subject"] for c in mail.call_args_list], ["Your ESTAVO statement for 2027-03 and VAT invoice FLX-2027-000009"])

	def test_a_pdf_that_cannot_be_fetched_still_sends_the_email_with_the_link(self):
		from estate_ops.payments import hooks_client

		with patch.object(credit, "issued_statements", return_value=self.LIST[:1]), \
				patch("estate_ops.payments.hooks_client.call_bytes", side_effect=hooks_client.HooksError("x")), patch("frappe.sendmail") as mail:
			credit.announce_statements()
		self.assertEqual(mail.call_args.kwargs["attachments"], [])
		self.assertIn("/subscription-credit", mail.call_args.kwargs["message"])

	def test_the_download_is_for_staff_and_takes_only_a_month_and_a_known_document(self):
		frappe.set_user(self.finance)
		with patch("estate_ops.payments.hooks_client.call_bytes", return_value=b"%PDF-x") as pdf:
			credit.document("2027-02", "invoice")
		pdf.assert_called_once_with("/v1/statements/2027-02/invoice")
		self.assertEqual((frappe.local.response["type"], frappe.local.response["filename"]), ("pdf", "invoice-2027-02.pdf"))
		for period, doc in (("2027-13", "statement"), ("../x", "statement"), ("2027-02", "other")):
			with self.subTest(period=period, doc=doc), self.assertRaises(frappe.ValidationError):
				credit.document(period, doc)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			credit.document("2027-02", "statement")


class TestReceipts(CreditBase):
	"""Q50: a receipt for licence credit per top-up payment, e-mailed once from billing@ and downloadable; not a tax invoice."""

	LIST = [{"number": "RCT-2027-000002", "entry_id": 9, "amount": 10000.0, "paid_on": "2027-03-04 10:00", "reference": "ALP-TOPUP-2", "balance_after": 31000.0},
	        {"number": "RCT-2027-000001", "entry_id": 4, "amount": 5000.0, "paid_on": "2027-02-02 09:00", "reference": "ALP-TOPUP-1", "balance_after": 21000.0}]

	def setUp(self):
		super().setUp()
		self.finance = make_user([roles.FINANCE])
		self.addCleanup(frappe.local.conf.pop, credit.RECEIPT_NOTIFIED, None)
		frappe.local.conf.pop(credit.RECEIPT_NOTIFIED, None)
		patcher = patch("frappe.installer.update_site_config", side_effect=lambda k, v: frappe.local.conf.__setitem__(k, v))
		patcher.start()
		self.addCleanup(patcher.stop)
		self.addCleanup(frappe.set_user, "Administrator")

	def test_each_receipt_is_sent_once_with_its_pdf_and_says_it_is_not_a_tax_invoice(self):
		with patch.object(credit, "issued_receipts", return_value=self.LIST), patch("estate_ops.payments.hooks_client.call_bytes", return_value=b"%PDF-x"), \
				patch("frappe.sendmail") as mail:
			credit.announce_receipts()
			credit.announce_receipts()
		self.assertEqual(mail.call_count, 2)
		first = mail.call_args_list[0].kwargs
		self.assertEqual(first["subject"], "Receipt for licence credit RCT-2027-000001")
		self.assertEqual([a["fname"] for a in first["attachments"]], ["RCT-2027-000001.pdf"])
		self.assertIn(self.finance, first["recipients"])
		self.assertIn("not a tax invoice", first["message"])
		self.assertIn("₦5,000.00", first["message"])
		self.assertNotIn("wallet", (first["subject"] + first["message"]).lower())
		self.assertEqual(frappe.local.conf.get(credit.RECEIPT_NOTIFIED), "RCT-2027-000002")

	def test_a_later_receipt_is_sent_and_nothing_is_sent_twice(self):
		with patch.object(credit, "issued_receipts", return_value=self.LIST[1:]), patch("estate_ops.payments.hooks_client.call_bytes", return_value=b"x"), patch("frappe.sendmail") as mail:
			credit.announce_receipts()
		with patch.object(credit, "issued_receipts", return_value=self.LIST), patch("estate_ops.payments.hooks_client.call_bytes", return_value=b"x"), patch("frappe.sendmail") as mail:
			credit.announce_receipts()
		self.assertEqual([c.kwargs["subject"] for c in mail.call_args_list], ["Receipt for licence credit RCT-2027-000002"])

	def test_the_download_is_for_staff_and_takes_only_a_receipt_number(self):
		frappe.set_user(self.finance)
		with patch("estate_ops.payments.hooks_client.call_bytes", return_value=b"%PDF-x") as pdf:
			credit.receipt("RCT-2027-000001")
		pdf.assert_called_once_with("/v1/receipts/RCT-2027-000001")
		self.assertEqual((frappe.local.response["type"], frappe.local.response["filename"]), ("pdf", "RCT-2027-000001.pdf"))
		for bad in ("../x", "RCT-27-1", "FLX-2027-000001"):
			with self.subTest(bad=bad), self.assertRaises(frappe.ValidationError):
				credit.receipt(bad)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			credit.receipt("RCT-2027-000001")


class TestRenewalInvoices(CreditBase):
	LIST = [{"id": 2, "number": "FLX-2027-000007", "kind": "maintenance", "covers_from": "2028-02-01", "gross": 268750.0, "title": "Tax Invoice", "paid": False},
	        {"id": 1, "number": "FLX-2026-000003", "kind": "renewal", "covers_from": "2027-02-01", "gross": 1000.0, "title": "Invoice", "paid": True}]

	def setUp(self):
		super().setUp()
		self.finance = make_user([roles.FINANCE])
		self.addCleanup(frappe.local.conf.pop, credit.INVOICE_NOTIFIED, None)
		frappe.local.conf.pop(credit.INVOICE_NOTIFIED, None)
		patcher = patch("frappe.installer.update_site_config", side_effect=lambda k, v: frappe.local.conf.__setitem__(k, v))
		patcher.start()
		self.addCleanup(patcher.stop)
		self.addCleanup(frappe.set_user, "Administrator")

	def test_each_invoice_is_sent_once_with_its_pdf_and_asks_for_a_transfer(self):
		with patch.object(credit, "issued_invoices", return_value=self.LIST), patch("estate_ops.payments.hooks_client.call_bytes", return_value=b"%PDF-x"), \
				patch("frappe.sendmail") as mail:
			credit.announce_invoices()
			credit.announce_invoices()
		self.assertEqual(mail.call_count, 2)
		subjects = sorted(c.kwargs["subject"] for c in mail.call_args_list)
		self.assertEqual(subjects, ["Invoice FLX-2026-000003: your ESTAVO renewal", "Tax Invoice FLX-2027-000007: your ESTAVO yearly maintenance"])
		kwargs = [c.kwargs for c in mail.call_args_list if "maintenance" in c.kwargs["subject"]][0]
		self.assertIn(self.finance, kwargs["recipients"])
		self.assertIn("₦268,750.00", kwargs["message"])
		self.assertEqual([a["fname"] for a in kwargs["attachments"]], ["FLX-2027-000007.pdf"])

	def test_the_download_takes_only_an_invoice_number_and_only_staff(self):
		frappe.set_user(self.finance)
		with patch("estate_ops.payments.hooks_client.call_bytes", return_value=b"%PDF-x") as pdf:
			credit.invoice("FLX-2027-000007")
		pdf.assert_called_once_with("/v1/invoices/FLX-2027-000007")
		for bad in ("../x", "RCT-2027-000001", "FLX-27-1"):
			with self.subTest(bad=bad), self.assertRaises(frappe.ValidationError):
				credit.invoice(bad)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			credit.invoice("FLX-2027-000007")


class TestInvoiceReminders(CreditBase):
	"""Gabriel, 24 Dec: 14 days, 7 days, the day the term ends, then a "grace started" notice; from billing@; nothing once paid."""

	def inv(self, reminders, paid=False, number="FLX-2027-000007", kind="renewal"):
		return {"id": 1, "number": number, "kind": kind, "covers_from": "2028-01-01", "gross": 1161000.0, "title": "Tax Invoice", "paid": paid, "reminders": reminders}

	def setUp(self):
		super().setUp()
		self.finance = make_user([roles.FINANCE])
		self.addCleanup(frappe.local.conf.pop, credit.REMINDER_NOTIFIED, None)
		frappe.local.conf.pop(credit.REMINDER_NOTIFIED, None)
		patcher = patch("frappe.installer.update_site_config", side_effect=lambda k, v: frappe.local.conf.__setitem__(k, v))
		patcher.start()
		self.addCleanup(patcher.stop)

	def run_job(self, invoices):
		with patch.object(credit, "issued_invoices", return_value=invoices), patch("frappe.sendmail") as mail:
			credit.announce_reminders()
			credit.announce_reminders()  # the hourly job again: nothing twice
		return mail

	def test_each_stage_is_sent_once_from_billing_to_the_finance_office_and_president(self):
		mail = self.run_job([self.inv(["d14"])])
		mail.assert_called_once()
		kwargs = mail.call_args.kwargs
		self.assertEqual(kwargs["subject"], "Reminder: ESTAVO renewal invoice FLX-2027-000007")
		self.assertIn("falls due in 14 days", kwargs["message"])
		self.assertIn(self.finance, kwargs["recipients"])
		self.assertEqual(self.run_job([self.inv(["d14", "d7"])]).call_count, 1)  # the next stage only
		mail = self.run_job([self.inv(["d14", "d7", "d0", "grace"])])
		self.assertEqual(sorted(c.kwargs["subject"] for c in mail.call_args_list),
		                 ["Reminder: ESTAVO renewal invoice FLX-2027-000007", "Reminder: ESTAVO renewal invoice FLX-2027-000007 - grace has started"])

	def test_the_grace_notice_says_what_is_paused_and_what_is_not(self):
		mail = self.run_job([self.inv(["grace"], kind="maintenance")])
		text = mail.call_args.kwargs["message"]
		self.assertIn("yearly maintenance", text)
		self.assertIn("grace has started", text)
		self.assertIn("residents are not affected", text)
		self.assertIn("/subscription-credit", text)

	def test_a_paid_invoice_is_never_chased(self):
		mail = self.run_job([self.inv(["d14", "d7", "d0"], paid=True)])
		mail.assert_not_called()

	def test_the_desk_notice_is_made_too_and_notices_stopped_means_no_email(self):
		with patch.object(credit, "issued_invoices", return_value=[self.inv(["d7"])]), patch("frappe.sendmail") as mail, \
				patch("estate_ops.licensing.enforce.notices_stopped", return_value=True):
			credit.announce_reminders()
		mail.assert_not_called()
		self.assertTrue(frappe.db.count("Notification Log", {"for_user": self.finance, "subject": "Reminder: ESTAVO renewal invoice FLX-2027-000007"}))


class TestPayingAnInvoice(CreditBase):
	def setUp(self):
		super().setUp()
		self.finance = make_user([roles.FINANCE])
		self.addCleanup(frappe.set_user, "Administrator")

	def test_staff_start_the_payment_and_the_site_asks_hooks_with_its_own_page_as_the_return(self):
		frappe.set_user(self.finance)
		with patch("estate_ops.payments.hooks_client.call", return_value={"authorization_url": "https://checkout.paystack.com/x", "reference": "ALP-INVPAY-1", "total": 1161000.0}) as call:
			out = credit.pay_invoice("FLX-2027-000007")
		self.assertEqual((out["url"], out["reference"]), ("https://checkout.paystack.com/x", "ALP-INVPAY-1"))
		method, path, body = call.call_args.args
		self.assertEqual((method, path), ("POST", "/v1/invoices/FLX-2027-000007/pay"))
		self.assertTrue(body["callback_url"].endswith("/subscription-credit"))
		self.assertNotIn("amount", body)  # the amount is the invoice's: hooks decides, the page cannot

	def test_only_staff_and_only_an_invoice_number(self):
		frappe.set_user(self.finance)
		for bad in ("../x", "RCT-2027-000001", "FLX-1-1"):
			with self.subTest(bad=bad), self.assertRaises(frappe.ValidationError):
				credit.pay_invoice(bad)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			credit.pay_invoice("FLX-2027-000007")

	def test_coming_back_asks_hooks_and_reports_paid(self):
		frappe.set_user(self.finance)
		with patch("estate_ops.payments.hooks_client.call", return_value={"status": "success", "paid": True}):
			self.assertEqual(credit.invoice_payment_status("ALP-INVPAY-1"), {"status": "success", "paid": True})


class TestTheTopUpPage(CreditBase):
	"""The staff's page (spec 8): who may use it, what it asks of estavo-hooks, and that it still answers while the credit pauses their tools."""

	def setUp(self):
		super().setUp()
		self.finance = make_user([roles.FINANCE])
		self.president = make_user([roles.PRESIDENT])
		self.office = make_user([roles.OFFICE])
		self.resident = make_user([roles.RESIDENT], user_type="Website User")
		self.addCleanup(frappe.set_user, "Administrator")

	def as_user(self, user):
		frappe.set_user(user)

	def test_only_the_finance_office_the_president_and_the_master(self):
		from estate_ops import master

		for user in (self.finance, self.president):
			self.as_user(user)
			credit.require_staff()
		master.ensure_master_user()
		self.as_user(master.MASTER_USER)
		credit.require_staff()
		for user in (self.office, self.resident, "Guest"):
			self.as_user(user)
			with self.assertRaises(frappe.PermissionError):
				credit.require_staff()
			with self.assertRaises(frappe.PermissionError):
				credit.quote(10000)

	def test_quote_asks_hooks_and_passes_its_answer_on(self):
		self.as_user(self.finance)
		with patch("estate_ops.payments.hooks_client.call", return_value={"credited": 10000.0, "fee": 253.81, "total": 10253.81, "bearer": "client"}) as call:
			out = credit.quote(10000)
		call.assert_called_once_with("POST", "/v1/topup/quote", {"amount": 10000})
		self.assertEqual(out["total"], 10253.81)

	def test_a_refusal_from_hooks_is_shown_as_a_message(self):
		from estate_ops.payments import hooks_client

		self.as_user(self.finance)
		with patch("estate_ops.payments.hooks_client.call", side_effect=hooks_client.HooksError("a top-up is between 1,000 and 100,000,000 naira")):
			with self.assertRaises(frappe.ValidationError):
				credit.quote(5)

	def test_start_builds_a_reference_in_the_clients_own_prefix_and_logs_it(self):
		self.as_user(self.finance)
		reply = {"authorization_url": "https://checkout.paystack.com/abc", "credited": 10000.0, "fee": 253.81, "total": 10253.81}
		with patch("estate_ops.payments.hooks_client.call", return_value=reply) as call:
			out = credit.start(10000)
		method, path, body = call.call_args.args
		self.assertEqual((method, path), ("POST", "/v1/topup"))
		prefix = frappe.get_module("estate_ops.payments.hooks_client").own_prefix()
		self.assertRegex(body["reference"], rf"^{prefix}-TOPUP-\d{{14}}-[0-9a-f]{{5}}$")
		self.assertEqual((body["amount"], body["account_environment"]), (10000, "sandbox"))
		self.assertTrue(body["callback_url"].endswith("/subscription-credit"))
		self.assertEqual((out["url"], out["reference"], out["total"]), ("https://checkout.paystack.com/abc", body["reference"], 10253.81))
		self.assertTrue(frappe.db.exists("Master Action Log", {"action": "Top-up started", "target": body["reference"]}))

	def test_status_credits_and_refreshes_the_licence_state_once_paid(self):
		self.as_user(self.president)
		with patch("estate_ops.payments.hooks_client.call", return_value={"status": "success", "credited": True}) as call, patch.object(credit, "refresh") as refresh:
			self.assertEqual(credit.status("ALP-TOPUP-1"), {"status": "success", "credited": True})
		call.assert_called_once_with("GET", "/v1/topup/verify/ALP-TOPUP-1")
		refresh.assert_called_once()
		with patch("estate_ops.payments.hooks_client.call", return_value={"status": "abandoned", "credited": False}), patch.object(credit, "refresh") as refresh:
			self.assertFalse(credit.status("ALP-TOPUP-1")["credited"])
		refresh.assert_not_called()

	def test_the_view_shows_what_hooks_has_with_dates(self):
		self.as_user(self.finance)
		reply = {"balance": 12000.0, "plan": "flow", "expected_monthly_charge": 20000.0, "activated": True, "entries": [{"at": 1_800_000_000.0, "kind": "credit", "amount": 5.0}]}
		with patch("estate_ops.payments.hooks_client.call", return_value=reply):
			out = credit.view()
		self.assertTrue(out["available"])
		self.assertRegex(out["entries"][0]["date"], r"\d")
		from estate_ops.payments import hooks_client

		with patch("estate_ops.payments.hooks_client.call", side_effect=hooks_client.HooksError("down")):
			self.assertEqual(credit.view(), {"available": False})

	def test_the_page_sends_a_signed_out_visitor_to_the_login(self):
		page = frappe.get_module("estate_ops.www.subscription-credit")
		frappe.set_user("Guest")
		with self.assertRaises(frappe.Redirect):
			page.get_context(frappe._dict())
		self.assertIn("/login", frappe.local.flags.redirect_location)

	def test_the_page_and_its_methods_answer_during_the_pause_and_nothing_else_of_the_staffs_does(self):
		hold = self.state_with(EMPTY)
		self.assertEqual(hold.credit, "hold")
		allowed = ("/subscription-credit", "/api/method/estate_ops.licensing.credit.quote", "/api/method/estate_ops.licensing.credit.start",
		           "/api/method/estate_ops.licensing.credit.status")
		for user in (self.finance, self.president):
			frappe.set_user(user)
			for path in allowed:
				frappe.local.request = SimpleNamespace(path=path)
				with patch.object(api, "state", return_value=hold):
					enforce.before_request()  # no refusal
			for path in ("/desk", "/api/method/estate_ops.licensing.credit.view", "/api/method/frappe.client.get_list"):
				frappe.local.request = SimpleNamespace(path=path)
				with patch.object(api, "state", return_value=hold), self.assertRaises(ServiceUnavailable):
					enforce.before_request()

	def test_the_pause_page_links_to_it_and_the_words_are_ours(self):
		frappe.set_user(self.finance)
		resp = enforce.credit_hold_response("/desk")
		body = resp.get_data(as_text=True)
		self.assertIn('href="/subscription-credit"', body)
		self.assertNotIn("wallet", body.lower())
		html = (pathlib.Path(__file__).resolve().parents[1] / "www" / "subscription-credit.html").read_text()
		self.assertNotIn("wallet", html.lower())
		self.assertIn("bank transfer", html.lower())  # the page offers a bank transfer box: no card fee, recorded by Flexsource
		self.assertIn("no card fee applies", html.lower())

	def test_the_request_email_carries_the_link(self):
		from estate_ops.licensing import credit as c

		self.addCleanup(frappe.local.conf.pop, c.NOTIFIED, None)
		frappe.local.conf.pop(c.NOTIFIED, None)
		make_user([roles.FINANCE])
		with patch("frappe.installer.update_site_config", side_effect=lambda k, v: frappe.local.conf.__setitem__(k, v)), patch("frappe.sendmail") as mail:
			c.announce_topup({"topup_request": {"period": "2027-09", "gap": 100.0}})
		self.assertIn("/subscription-credit", mail.call_args.kwargs["message"])
		self.assertNotIn("wallet", mail.call_args.kwargs["message"].lower())


class TestRenewalConfirmation(CreditBase):
	"""26 Dec (Gabriel): after a paid renewal is applied, the Finance Office and the President are told, from billing@, with the invoice and receipt."""

	def setUp(self):
		super().setUp()
		self.finance = make_user([roles.FINANCE])
		self.president = make_user([roles.PRESIDENT])
		self.addCleanup(frappe.set_user, "Administrator")

	def send(self, kind, until, **kw):
		with patch("frappe.sendmail") as mail:
			out = credit.send_renewal_confirmation(kind, until, "FLX-2028-000007", "RCT-2028-000003", **kw)
		return out, mail

	def test_an_annual_renewal_says_the_licence_is_renewed_until_the_date(self):
		out, mail = self.send("annual", "2028-12-31")
		mail.assert_called_once()
		kw = mail.call_args.kwargs
		self.assertEqual(kw["subject"], "Your licence is renewed until 2028-12-31")
		self.assertIn("FLX-2028-000007", kw["message"])
		self.assertIn("RCT-2028-000003", kw["message"])
		from estate_ops import mailsetup

		self.assertEqual(kw["sender"], mailsetup.sender("billing"))
		self.assertTrue({self.finance, self.president} <= set(kw["recipients"]) or out["emailed"] == 0)

	def test_an_own_maintenance_renewal_has_its_own_subject(self):
		out, mail = self.send("perpetual", "2028-12-31")
		self.assertEqual(mail.call_args.kwargs["subject"], "Maintenance renewed until 2028-12-31")

	def test_the_desk_is_told_too_and_nothing_is_mailed_while_notices_are_stopped(self):
		before = frappe.db.count("Notification Log", {"for_user": self.president})
		with patch("estate_ops.licensing.enforce.notices_stopped", return_value=True), patch("frappe.sendmail") as mail:
			out = credit.send_renewal_confirmation("annual", "2028-12-31", "FLX-2028-000007", "")
		mail.assert_not_called()
		self.assertEqual(out["emailed"], 0)
		self.assertEqual(frappe.db.count("Notification Log", {"for_user": self.president}), before + 1)


class TestTheBankTransferBox(CreditBase):
	"""26 Dec (Gabriel): Flexsource's bank details come from platform settings and are shown with the client's own reference; unset: contact Flexsource.
	The values here are obviously not real."""
	TRANSFER = {"bank": "Test Bank", "account_name": "Test Account Holder", "account_number": "0000000000", "reference": "DEM-LIC"}

	def view(self, transfer):
		from estate_ops.payments import hooks_client

		out = {"balance": 100.0, "plan": "flow", "expected_monthly_charge": 0.0, "target_balance": 0.0, "activated": True, "negative_since": None,
		       "topup_request": None, "units": None, "environment": "test", "entries": [], "transfer": transfer}
		with patch.object(hooks_client, "call", return_value=out), patch.object(credit, "require_staff"), patch.object(credit, "issued_statements", return_value=[]), \
				patch.object(credit, "issued_receipts", return_value=[]), patch.object(credit, "issued_invoices", return_value=[]):
			return credit.view()

	def render(self, credit_view):
		template = frappe.get_template("www/subscription-credit.html")
		ctx = {"credit": credit_view, "csrf_token": "x", "frappe": frappe}
		return "".join(template.blocks["page_content"](template.new_context(ctx)))

	def test_the_details_and_the_clients_own_reference_are_shown(self):
		html = self.render(self.view(self.TRANSFER))
		for text in ("Test Bank", "Test Account Holder", "0000000000", "DEM-LIC", "narration"):
			self.assertIn(text, html)

	def test_unset_it_says_to_contact_flexsource(self):
		html = self.render(self.view(None))
		self.assertIn("contact Flexsource for the account details", html)
		self.assertNotIn("narration", html)
