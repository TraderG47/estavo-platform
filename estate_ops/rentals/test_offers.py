"""Rent module R4d: renewal offers (rent spec 11): terms, the renter's confirmed answer, the renewal lease as a Draft, the unopened alert and the lapse."""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, flt, getdate, today

from estate_ops.rentals import notice_gate, offer_page, offers, reviews
from estate_ops.rentals.test_invoicing import InvoiceBase


class OfferBase(InvoiceBase):
	def setUp(self):
		super().setUp()
		self.doc = self.monthly()
		self.start = add_days(self.doc.end_date, 1)
		self.end = add_days(add_months(self.start, 12), -1)
		p = patch.object(offers.secrets, "token_urlsafe", return_value="offer-" + frappe.generate_hash(length=10))
		self.token = p.start().return_value
		self.addCleanup(p.stop)
		self.sent = []
		p = patch.object(reviews, "deliver_code", side_effect=lambda review, code: self.sent.append(code))
		p.start()
		self.addCleanup(p.stop)

	def create(self, **kw):
		return offers.create(self.doc.name, str(kw.pop("end_date", self.end)), **kw)

	def sent_offer(self, **kw):
		name = self.create(**kw)
		with patch.object(offers, "_tell_renter"):
			offers.serve(name)
		return name

	def status(self, name):
		return frappe.db.get_value("Renewal Offer", name, "status")


class TestTheOffer(OfferBase):
	def test_the_terms_default_to_the_day_after_and_the_rent_now(self):
		reviews.create(self.doc.name, reason="Market rent", percent=10)  # an open review does not block an offer
		doc = frappe.get_doc("Renewal Offer", self.create())
		self.assertEqual((getdate(doc.start_date), flt(doc.rent_amount), doc.rent_frequency, doc.status), (getdate(self.start), 250000.0, "Monthly", "Draft"))

	def test_a_term_that_is_not_whole_periods_is_refused_and_so_is_a_second_offer(self):
		with self.assertRaisesRegex(frappe.ValidationError, "whole number"):
			self.create(end_date=add_days(self.end, 10))
		self.create()
		with self.assertRaisesRegex(frappe.ValidationError, "already has"):
			self.create()

	def test_a_rent_in_force_after_an_accepted_review_is_the_default(self):
		name = reviews.create(self.doc.name, reason="Market rent", percent=10)
		with patch.object(reviews, "_tell_renter"):
			reviews.serve(name)
		frappe.db.set_value("Rent Review", name, "status", "Effective")
		self.assertEqual(flt(frappe.db.get_value("Renewal Offer", self.create(), "rent_amount")), reviews.rent_for(self.doc, self.start))

	def test_sending_opens_it_until_a_date_before_the_new_term(self):
		name = self.sent_offer()
		doc = frappe.get_doc("Renewal Offer", name)
		self.assertEqual(doc.status, "Offered")
		self.assertLess(getdate(doc.valid_until), getdate(self.start))
		self.assertTrue(frappe.db.exists("Lease Change Log", {"lease": self.doc.name, "field": "Renewal offer"}))

	def test_withdrawing_needs_a_reason_and_only_works_before_an_answer(self):
		name = self.sent_offer()
		with self.assertRaises(frappe.ValidationError):
			offers.withdraw(name, "x")
		offers.withdraw(name, "landlord is selling")
		self.assertEqual(self.status(name), "Withdrawn")
		with self.assertRaises(frappe.ValidationError):
			offers.withdraw(name, "again")


class TestTheAnswer(OfferBase):
	def proof(self, name):
		p = patch.object(notice_gate, "read_cookie", return_value=notice_gate.proof(frappe.get_doc("Renewal Offer", name)))
		p.start()
		self.addCleanup(p.stop)

	def post(self, action, **kw):
		with patch.object(frappe, "form_dict", frappe._dict()):
			offer_page.act(self.token, action, **kw)
		return offer_page.take_flash(self.token)

	def test_a_bare_visit_shows_no_terms_and_records_nothing(self):
		name = self.sent_offer()
		for _ in range(3):
			page = offer_page.state(self.token)
		self.assertEqual(page["stage"], "gate")
		self.assertNotIn("rent", page)
		self.assertEqual(frappe.db.get_value("Renewal Offer", name, ["opened_on", "open_count"]), (None, 0))
		self.assertEqual(offer_page.state("nonsense"), {"ok": False})

	def test_the_code_confirms_and_then_the_terms_and_buttons_show(self):
		name = self.sent_offer()
		self.post("view")
		self.assertEqual((len(self.sent), offer_page.state(self.token)["stage"]), (1, "code"))
		self.post("verify", code=self.sent[0])
		self.assertTrue(frappe.db.get_value("Renewal Offer", name, "opened_on"))
		self.proof(name)
		page = offer_page.state(self.token)
		self.assertEqual((page["stage"], page["open"]), ("notice", True))
		self.assertIn("250,000.00", page["rent"])

	def test_an_answer_without_the_confirmation_is_refused(self):
		name = self.sent_offer()
		self.assertIn("View the offer first", self.post("accept") or "")
		self.assertEqual(self.status(name), "Offered")

	def test_accepting_makes_the_renewal_lease_as_a_draft_for_staff(self):
		name = self.sent_offer()
		offers.confirm_opening(self.token, "Code by e-mail")
		self.proof(name)
		self.assertIsNone(self.post("accept"))
		doc = frappe.get_doc("Renewal Offer", name)
		self.assertEqual(doc.status, "Accepted")
		new = frappe.get_doc("Lease", doc.renewal_lease)
		self.assertEqual((new.status, new.renewed_from, getdate(new.start_date), getdate(new.end_date), flt(new.rent_amount)), ("Draft", self.doc.name, getdate(self.start), getdate(self.end), 250000.0))
		self.assertEqual(frappe.db.get_value("Lease", self.doc.name, "status"), "Active")  # the old lease becomes Renewed only when staff activate the new one

	def test_declining_alerts_the_office_and_makes_no_lease(self):
		name = self.sent_offer()
		with patch.object(reviews, "_alert") as alerted:
			offers.respond(self.token, "decline", "moving abroad")
		self.assertEqual((self.status(name), alerted.called), ("Declined", True))
		self.assertFalse(frappe.db.get_value("Renewal Offer", name, "renewal_lease"))
		with self.assertRaises(frappe.ValidationError):
			offers.respond(self.token, "accept")

	def test_a_lapsed_offer_cannot_be_accepted(self):
		name = self.sent_offer()
		frappe.db.set_value("Renewal Offer", name, "valid_until", add_days(today(), -1))
		with self.assertRaises(frappe.ValidationError):
			offers.respond(self.token, "accept")

	def test_service_by_hand_needs_a_scan_and_a_recorded_acceptance_makes_the_draft(self):
		name = self.sent_offer()
		with self.assertRaises(frappe.ValidationError):
			offers.record_service(name, "By hand", today(), "")
		offers.record_service(name, "By hand", today(), "/private/files/served.pdf")
		self.assertEqual(frappe.db.get_value("Renewal Offer", name, "served_how"), "By hand")
		with self.assertRaises(frappe.ValidationError):
			offers.record_acceptance(name, "x")
		new = offers.record_acceptance(name, "Signed letter of today")
		self.assertEqual((self.status(name), frappe.db.get_value("Lease", new, "status")), ("Accepted", "Draft"))


class TestTheDailyJob(OfferBase):
	def test_an_unopened_offer_alerts_once_and_sends_a_fresh_link(self):
		name = self.sent_offer()
		frappe.db.set_value("Renewal Offer", name, "offered_on", add_days(today(), -4))
		old = frappe.db.get_value("Renewal Offer", name, "token_hash")
		with patch.object(reviews, "_alert") as alerted, patch.object(offers, "_tell_renter") as sent, patch.object(offers.secrets, "token_urlsafe", return_value="fresh-offer-token"):
			first, second = offers.daily(self.company), offers.daily(self.company)
		self.assertEqual((first["alerted"], second["alerted"], sent.call_count, alerted.call_count), (1, 0, 1, 1))
		self.assertNotEqual(frappe.db.get_value("Renewal Offer", name, "token_hash"), old)

	def test_an_opened_offer_is_not_alerted_as_unopened(self):
		name = self.sent_offer()
		offers.confirm_opening(self.token, "Code by e-mail")
		frappe.db.set_value("Renewal Offer", name, "offered_on", add_days(today(), -4))
		with patch.object(reviews, "_alert"):
			self.assertEqual(offers.daily(self.company)["alerted"], 0)

	def test_an_offer_nobody_answered_lapses_once_and_the_office_is_told(self):
		name = self.sent_offer()
		frappe.db.set_value("Renewal Offer", name, "valid_until", add_days(today(), -1))
		with patch.object(reviews, "_alert") as alerted:
			first, second = offers.daily(self.company), offers.daily(self.company)
		self.assertEqual((self.status(name), first["lapsed"] >= 1, second["lapsed"], alerted.called), ("Lapsed", True, 0, True))  # >= 1: offers left by earlier runs on this shared test site lapse too
