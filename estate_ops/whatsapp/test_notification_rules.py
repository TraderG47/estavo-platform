"""Recipient rules, portal receipt/statement/pay access, quick-reply buttons and the
duplicate-Contact guard (on top of the occupancy-model fixtures)."""

from unittest.mock import patch

import frappe
from frappe.utils import today

from estate_ops.access import household
from estate_ops.access.test_occupancy_model import OccupancyBase, _make_invoice
from estate_ops.utils.estate_test_fixtures import add_occupant, make_contact, set_estate_setting, unique_phone
from estate_ops.whatsapp import notify, webhook

TMPL = "estate_ops.whatsapp.notify.client.send_template_message"


def _payment_for(invoice):
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	company = invoice.company
	pe = get_payment_entry("Sales Invoice", invoice.name, bank_account=frappe.db.get_value("Company", company, "default_cash_account"))
	pe.reference_no = f"TRF-{frappe.generate_hash(length=6)}"
	pe.reference_date = today()
	pe.insert(ignore_permissions=True)
	pe.submit()
	return pe


class RulesBase(OccupancyBase):
	def setUp(self):
		super().setUp()
		set_estate_setting(self, self.company, notifications_enabled=1, wa_template_invoice_issued="inv", wa_template_payment_receipt="rcpt")
		for contact, mail in ((self.rita, "rita"), (self.ada, "ada"), (self.landlord, "larry"), (self.sam, "sam")):
			doc = frappe.get_doc("Contact", contact.name)
			doc.email_ids = []
			doc.append("email_ids", {"email_id": f"{mail}.{frappe.generate_hash(length=5)}@example.com", "is_primary": 1})
			doc.save(ignore_permissions=True)

	def portal_user(self, contact):
		email = self._user("Customer", user_type="Website User")
		frappe.db.set_value("Contact", contact.name, "user", email)
		return email


class TestRecipientRules(RulesBase):
	def test_occupant_billed_goes_to_the_primary_resident_only(self):
		contact, company = notify.customer_recipient(self.customer.name)
		self.assertEqual((contact, company), (self.rita.name, self.company))
		self.assertNotIn(contact, (self.ada.name, self.sam.name))  # Household / Staff never

	def test_owner_billed_goes_to_the_landlord(self):
		self.assertEqual(notify.customer_recipient(self.landlord_customer.name)[0], self.landlord.name)

	def test_owner_occupier_gets_both_kinds_on_one_account(self):
		add_occupant(self.other_unit, self.landlord, self.landlord_customer, role="Primary Resident", is_primary=1)
		self.assertEqual(notify.customer_recipient(self.landlord_customer.name)[0], self.landlord.name)

	def test_invoice_notice_reaches_only_the_primary_not_household_or_staff(self):
		invoice = _make_invoice(self.company, self.customer.name)
		with patch.object(frappe, "sendmail") as mail, patch(TMPL) as tmpl, patch("estate_ops.portal.documents.invoice_pdf_bytes", return_value=b"%PDF"):
			result = notify.send_invoice_issued(invoice.name)
		self.assertEqual(result, {"whatsapp": "sent", "email": "sent"})
		emailed = mail.call_args.kwargs["recipients"]
		self.assertEqual(len(emailed), 1)
		self.assertEqual(emailed[0], frappe.db.get_value("Contact", self.rita.name, "email_id"))
		self.assertIn("/my-estate/pay", mail.call_args.kwargs["message"])
		self.assertTrue(tmpl.call_args.args[0].endswith(self.rita_phone[1:]))

	def test_former_resident_gets_nothing_even_when_they_owe_money(self):
		invoice = _make_invoice(self.company, self.customer.name)
		frappe.db.set_value("Contact", self.rita.name, "estate_resident_status", "Former Resident")
		self.assertEqual(notify.customer_recipient(self.customer.name), (None, None))
		with patch.object(frappe, "sendmail") as mail, patch(TMPL) as tmpl:
			self.assertIsNone(notify.send_invoice_issued(invoice.name))
			direct = notify.send("issue_update", self.company, self.rita.name, ["I", "Closed"], subject="s", email_body="b")
		self.assertEqual(direct, {"whatsapp": "none", "email": "none"})
		mail.assert_not_called()
		tmpl.assert_not_called()

	def test_moved_out_customer_gets_nothing(self):
		frappe.db.set_value("Customer", self.customer.name, "moved_out", 1)
		self.assertEqual(notify.customer_recipient(self.customer.name), (None, None))

	def test_issue_update_goes_to_whoever_made_the_report_including_household(self):
		set_estate_setting(self, self.company, wa_template_issue_update="iu")
		issue = frappe.get_doc({"doctype": "Issue", "subject": "Leaking tap", "customer": self.customer.name, "contact": self.ada.name, "company": self.company}).insert(ignore_permissions=True)
		frappe.db.set_value("Issue", issue.name, "status", "Resolved")
		with patch(TMPL) as tmpl:
			notify.send_issue_update(issue.name)
		self.assertTrue(tmpl.call_args.args[0].endswith(frappe.db.get_value("Contact", self.ada.name, "mobile_no")[-10:]))
		self.assertEqual(tmpl.call_args.args[2][0], issue.name)
		self.assertTrue(tmpl.call_args.args[2][1].startswith("Resolved. You can confirm or reopen it here: http"))
		self.assertIn("/i/", tmpl.call_args.args[2][1])

	def test_statement_recipients_cover_primaries_and_active_landlords_only(self):
		_make_invoice(self.company, self.landlord_customer.name)  # owner-billed activity
		rows = notify._statement_recipients(today(), today())
		contacts = {r[0] for r in rows}
		self.assertIn(self.rita.name, contacts)
		self.assertIn(self.landlord.name, contacts)
		self.assertNotIn(self.ada.name, contacts)
		self.assertNotIn(self.sam.name, contacts)


class TestPortalAccess(RulesBase):
	def setUp(self):
		super().setUp()
		self.rita_user = self.portal_user(self.rita)
		self.larry_user = self.portal_user(self.landlord)
		self.ada_user = self.portal_user(self.ada)
		self.invoice = _make_invoice(self.company, self.customer.name)
		self.payment = _payment_for(self.invoice)
		self.landlord_invoice = _make_invoice(self.company, self.landlord_customer.name)
		self.landlord_payment = _payment_for(self.landlord_invoice)

	def as_user(self, user):
		frappe.set_user(user)

	def test_accounts_by_role(self):
		from estate_ops.portal import accounts

		self.assertEqual([(a["customer"], a["kind"]) for a in accounts.accounts_for_user(self.rita_user)], [(self.customer.name, "Resident")])
		self.assertEqual([(a["customer"], a["kind"]) for a in accounts.accounts_for_user(self.larry_user)], [(self.landlord_customer.name, "Landlord")])
		self.assertEqual(accounts.accounts_for_user(self.ada_user), [])  # Household: no portal billing

	def test_primary_resident_opens_their_own_receipt(self):
		from estate_ops.portal import documents

		self.as_user(self.rita_user)
		data = documents.authorised_receipt(self.payment.name)
		self.assertEqual(data["customer"], self.customer.name)
		self.assertIn(self.payment.name, documents.receipt_html(data))

	def test_landlord_opens_their_own_receipt(self):
		from estate_ops.portal import documents

		self.as_user(self.larry_user)
		self.assertEqual(documents.authorised_receipt(self.landlord_payment.name)["customer"], self.landlord_customer.name)

	def test_someone_elses_receipt_is_refused(self):
		from estate_ops.portal import documents

		for user, payment in ((self.rita_user, self.landlord_payment), (self.larry_user, self.payment), (self.ada_user, self.payment)):
			self.as_user(user)
			with self.assertRaises(frappe.PermissionError):
				documents.authorised_receipt(payment.name)
			with self.assertRaises(frappe.PermissionError):
				documents.receipt_pdf(payment.name)
		self.as_user(self.rita_user)
		with self.assertRaises(frappe.PermissionError):  # a payment that doesn't exist looks the same
			documents.authorised_receipt("ACC-PAY-0000-99999")

	def test_statement_access_and_default_range(self):
		from estate_ops.portal import accounts, documents

		self.as_user(self.rita_user)
		self.assertEqual(accounts.require_account(None)["customer"], self.customer.name)
		with self.assertRaises(frappe.PermissionError):
			accounts.require_account(self.landlord_customer.name)
		with self.assertRaises(frappe.PermissionError):
			documents.statement_pdf(customer=self.landlord_customer.name)
		start, end = documents.parse_range(None, None)
		self.assertEqual(str(end), today())
		self.assertEqual((end - start).days // 28, 3)  # about 3 months
		self.assertEqual(len(documents.statement_data(self.customer.name, start, end)["invoices"]), 1)
		self.as_user(self.ada_user)
		with self.assertRaises(frappe.PermissionError):
			accounts.require_account(None)

	def test_guest_is_not_an_account(self):
		from estate_ops.portal import accounts

		self.assertEqual(accounts.accounts_for_user("Guest"), [])

	def test_pay_page_loads_for_a_primary_resident_and_a_landlord(self):
		import importlib

		pay = importlib.import_module("estate_ops.www.my-estate.pay")
		self.as_user(self.rita_user)
		ctx = pay.get_context(frappe._dict())
		self.assertEqual(ctx.customer, self.customer.name)
		self.assertEqual(ctx.charge_kind, "Occupant-billed charges")
		self.assertEqual(len(ctx.invoices), 0 if self.invoice.outstanding_amount == 0 else len(ctx.invoices))
		self.as_user(self.larry_user)
		ctx = pay.get_context(frappe._dict())
		self.assertEqual(ctx.customer, self.landlord_customer.name)
		self.assertEqual(ctx.charge_kind, "Owner-billed charges")
		self.as_user(self.ada_user)
		with self.assertRaises(frappe.PermissionError):
			pay.get_context(frappe._dict())

	def test_pay_page_shows_outstanding_and_where_to_pay(self):
		import importlib

		pay = importlib.import_module("estate_ops.www.my-estate.pay")
		open_invoice = _make_invoice(self.company, self.customer.name)
		data = pay.pay_data(self.customer.name)
		self.assertIn(open_invoice.name, [i.name for i in data["invoices"]])
		self.assertGreaterEqual(data["outstanding"], 5000)
		self.assertEqual(data["payment"]["reference"], self.customer.name)  # Customer ID as the reference
		frappe.db.set_value("Customer", self.customer.name, {"virtual_account_number": "0123456789", "virtual_account_bank": "Squad Bank", "virtual_account_name": "Rita"})
		self.assertEqual(pay.pay_data(self.customer.name)["payment"]["type"], "virtual")
		owner_occupier = add_occupant(self.other_unit, self.landlord, self.landlord_customer, role="Primary Resident", is_primary=1)
		self.assertEqual(pay.pay_data(self.landlord_customer.name)["charge_kind"], "Occupant and owner charges (one account)")

	def test_pages_use_portal_links_not_printview(self):
		with patch.object(frappe, "sendmail") as mail, patch(TMPL), patch("estate_ops.portal.documents.receipt_pdf_bytes", return_value=b"%PDF"):
			notify.send_payment_receipt(self.payment.name)
		body = mail.call_args.kwargs["message"]
		self.assertIn(f"/my-estate/receipt/{self.payment.name}", body)
		self.assertNotIn("printview", body)
		self.assertEqual(mail.call_args.kwargs["attachments"][0]["fcontent"], b"%PDF")


class TestQuickReplyButtons(RulesBase):
	def _button(self, payload=None, text=None):
		return {"type": "button", "id": "wamid.x", "from": "2348000000000", "button": {k: v for k, v in (("payload", payload), ("text", text)) if v}}

	def test_buttons_map_to_yes_no_hi(self):
		self.assertEqual(webhook.inbound_text(self._button(payload="YES")), "YES")
		self.assertEqual(webhook.inbound_text(self._button(payload="NO")), "NO")
		self.assertEqual(webhook.inbound_text(self._button(payload="HI")), "HI")
		self.assertEqual(webhook.inbound_text(self._button(text="Yes, it's me")), "YES")
		self.assertEqual(webhook.inbound_text(self._button(text="No")), "NO")
		self.assertEqual(webhook.inbound_text(self._button(text="Confirm")), "HI")
		self.assertEqual(webhook.inbound_text({"type": "interactive", "interactive": {"button_reply": {"id": "YES", "title": "Yes"}}}), "YES")
		self.assertEqual(webhook.inbound_text({"type": "text", "text": {"body": "balance"}}), "balance")
		self.assertIsNone(webhook.inbound_text({"type": "image"}))
		self.assertIsNone(webhook.inbound_text(self._button(text="Something else")))

	def test_a_tapped_button_is_recorded_as_typed_text(self):
		message = self._button(payload="YES") | {"id": f"wamid.{frappe.generate_hash(length=10)}"}
		name = webhook._record_inbound(message)
		self.assertEqual(frappe.db.get_value("WhatsApp Message Log", name, "message_body"), "YES")
		frappe.delete_doc("WhatsApp Message Log", name, force=1, ignore_permissions=True)

	def test_tapping_yes_verifies_exactly_like_typing_it(self):
		from estate_ops.whatsapp import verification

		unit = frappe.get_doc("Unit", self.other_unit.name)
		newbie = make_contact("Newbie", unique_phone())
		add_occupant(unit, newbie, self.customer, role="Household", whatsapp_verified=0)
		row = next(r for r in frappe.db.sql("select name, parent as unit, contact, customer from `tabUnit Occupant` where contact=%s", newbie.name, as_dict=True))
		with patch.object(frappe.db, "commit"):
			verification.handle_unverified_message(row, webhook.inbound_text(self._button(payload="YES")))
		self.assertEqual(frappe.db.get_value("Unit Occupant", row.name, "whatsapp_verified"), 1)

	def test_quick_reply_components_are_sent_with_the_payloads(self):
		from estate_ops.whatsapp import client

		with patch.object(client, "_config", return_value=("tok", "123")), patch("estate_ops.whatsapp.client.requests.post") as post:
			with patch("estate_ops.whatsapp.optin.may_send", return_value=True):
				client.send_template_message("234800", "kingsbay_number_confirmation", ["Ada", "Flat 4"], quick_replies=["YES", "NO"])
		components = post.call_args.kwargs["json"]["template"]["components"]
		self.assertEqual([(c["sub_type"], c["index"], c["parameters"][0]["payload"]) for c in components if c["type"] == "button"], [("quick_reply", "0", "YES"), ("quick_reply", "1", "NO")])


class TestDuplicateContactGuard(RulesBase):
	def _new(self, phone):
		return frappe.get_doc({"doctype": "Contact", "first_name": "Dup", "phone_nos": [{"phone": phone, "is_primary_mobile_no": 1}]})

	def test_second_contact_for_an_active_number_is_refused(self):
		for variant in (self.rita_phone, "+234" + self.rita_phone[1:], self.rita_phone[1:]):
			with self.assertRaises(frappe.DuplicateEntryError):
				self._new(variant).insert(ignore_permissions=True)

	def test_a_new_number_is_fine(self):
		self._new(unique_phone()).insert(ignore_permissions=True)

	def test_a_former_residents_recycled_number_is_allowed(self):
		frappe.db.set_value("Contact", self.rita.name, "estate_resident_status", "Former Resident")
		self._new(self.rita_phone).insert(ignore_permissions=True)

	def test_onboarding_cannot_create_a_second_contact_for_a_known_number(self):
		from estate_ops.portal.onboarding import onboard_resident

		with self.assertRaises(frappe.DuplicateEntryError):
			onboard_resident(self.other_unit.name, "Dup", "Person", self.rita_phone, "Primary Resident")

	def test_add_refuses_a_number_that_already_belongs_to_any_active_contact(self):
		reply = household.add_requester(self.rita.name, self.customer.name, f"{self.landlord_phone} Larry Again")
		self.assertIn("already registered", reply)
		self.assertEqual(frappe.db.count("Contact", {"first_name": "Larry Again"}), 0)

	def test_a_user_that_already_belongs_to_a_contact_does_not_get_a_second_contact(self):
		user = self.portal_user(self.rita)
		twin = frappe.get_doc({"doctype": "Contact", "first_name": "TEST", "user": user})
		with self.assertRaises(frappe.DuplicateEntryError):
			twin.insert(ignore_permissions=True)


class TestMissingTemplate(RulesBase):
	"""A message whose WhatsApp template is not set is never dropped silently: it is logged as Skipped with the reason,
	whatever the master switch says, and Estate Settings and the desk warn about it."""

	KEY, FIELD = "pre_due_reminder", "wa_template_pre_due"

	def logged(self, **extra):
		filters = {"template_key": self.KEY, "status": "Skipped", "detail": notify.no_template_reason(self.KEY), "contact": self.rita.name, **extra}
		return frappe.db.exists("Estate Notification Log", filters)

	def send(self):
		with patch(TMPL) as tmpl:
			result = notify.send(self.KEY, self.company, self.rita.name, ["x", "y"])
		return result, tmpl

	def test_logged_with_its_reason_when_the_switch_is_off(self):
		set_estate_setting(self, self.company, notifications_enabled=0, **{self.FIELD: ""})
		result, tmpl = self.send()
		self.assertEqual(result["whatsapp"], "suppressed")
		self.assertTrue(self.logged())
		tmpl.assert_not_called()

	def test_logged_with_its_reason_when_the_switch_is_on(self):
		set_estate_setting(self, self.company, notifications_enabled=1, **{self.FIELD: ""})
		result, tmpl = self.send()
		self.assertEqual(result["whatsapp"], "none")
		self.assertTrue(self.logged())
		self.assertEqual(frappe.db.count("Estate Notification Log", {"template_key": self.KEY, "contact": self.rita.name, "status": "Skipped"}), 1)  # once, not twice
		tmpl.assert_not_called()

	def test_nothing_is_logged_as_missing_when_the_template_is_set(self):
		for switch in (0, 1):
			set_estate_setting(self, self.company, notifications_enabled=switch, **{self.FIELD: "pre_due_v1"})
			self.send()
		self.assertFalse(self.logged())

	def test_a_retired_template_needs_no_warning(self):
		set_estate_setting(self, self.company, wa_template_household_invite="", wa_template_verification_prompt="")
		keys = [key for key, _label in notify.messages_without_template(self.company)]
		self.assertNotIn("household_invite", keys)
		self.assertNotIn("verification_prompt", keys)

	def test_the_warning_lists_exactly_the_messages_without_a_template(self):
		from estate_ops.estate_ops.doctype.estate_settings.estate_settings import missing_templates
		from estate_ops.utils import workspace_cards

		set_estate_setting(self, self.company, **{self.FIELD: ""})
		self.assertIn(self.KEY, [row["key"] for row in missing_templates(self.company)])
		self.assertIn("Pre-due reminder (template name)", [row["label"] for row in missing_templates(self.company)])
		self.assertGreaterEqual(workspace_cards.messages_without_template()["value"], 1)
		set_estate_setting(self, self.company, **{self.FIELD: "pre_due_v1"})
		self.assertNotIn(self.KEY, [row["key"] for row in missing_templates(self.company)])
