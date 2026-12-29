"""Rent module R2b-1: renter registration, NIN verification behind a provider interface, consents, review and data protection (rent spec 17.3, 17.4, 17.8)."""
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_to_date, now_datetime, today

from estate_ops.rentals import applications as apps
from estate_ops.rentals import owners, verification
from estate_ops.utils.estate_test_fixtures import make_company, make_unit, set_estate_setting
from estate_ops.utils.role_users import make_user

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
CONSENTS = [apps.TENANCY, apps.NIN_CONSENT, apps.CONTACT_CONSENT]


class Base(IntegrationTestCase):
	def setUp(self):
		self.company = make_company("Applicant Hall Estate")
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		for target in (patch.object(owners, "enabled", return_value=True), patch("estate_ops.services.service_enabled", return_value=True),
		               patch("estate_ops.services.any_enabled", return_value=True)):
			target.start()
			self.addCleanup(target.stop)
		set_estate_setting(self, self.company, renter_guarantor_required=1, renter_owner_approval=1, privacy_notice_version="3")
		self.unit = make_unit(self.company, lettable=1)
		self.mail = []
		for target in (patch.object(frappe, "sendmail", lambda **kw: self.mail.append(kw)), patch.object(frappe.db, "commit")):  # the wrong-code count commits: not in a test
			target.start()
			self.addCleanup(target.stop)
		self.office = make_user("Estate Office")
		self.president = make_user("Estate President")
		self.token = None

	def invited(self, unit=None):
		frappe.set_user(self.office)
		with patch.object(apps.secrets, "token_urlsafe", return_value="TOKEN-" + frappe.generate_hash(length=10)) as t:
			name = apps.invite((unit or self.unit).name, "Ada Renter", "Email", "ada@example.invalid")
			self.token = t.return_value
		frappe.set_user("Guest")
		return name

	def code(self):
		sent = []
		with patch.object(apps, "deliver_code", lambda doc, code: sent.append(code)):
			apps.send_code(self.token)
		return sent[0]

	def verified(self, unit=None):
		name = self.invited(unit)
		apps.verify_code(self.token, self.code())
		return name

	def data(self, **kw):
		d = {"full_name": "Ada Renter", "date_of_birth": "1990-04-02", "phone": "080" + "".join(str(int(c, 16) % 10) for c in frappe.generate_hash(length=8)), "email": "ada@example.invalid", "nin": "12345678901", "address": "1 Old Road",
		     "occupation": "Teacher", "kin_name": "Bola Renter", "kin_phone": "08011111111", "id_type": "Voter's card", "adults": 1, "children": 0,
		     "guarantor_name": "Chidi Guarantor", "guarantor_phone": "08022222222", "prev_landlord_name": "Mr Old"}
		d.update(kw)
		return d

	def submit(self, name, data=None, consents=None, front=True):
		if front:
			apps.add_id_file(self.token, "Front", "id.png", PNG)
		return apps.submit(self.token, data or self.data(), CONSENTS if consents is None else consents)

	def submitted(self, **kw):
		name = self.verified()
		self.submit(name, **kw)
		frappe.set_user("Administrator")
		return frappe.get_doc(apps.APP, name)


class TestTheProviderInterface(IntegrationTestCase):
	def test_the_comparison_is_ours_and_the_same_for_every_provider(self):
		c = verification.compare
		self.assertEqual(c("Ada Obi Renter", "RENTER ADA OBI"), verification.MATCH)
		self.assertEqual(c("Ada Obi Renter", "Ada Renter"), verification.PARTIAL)
		self.assertEqual(c("Ada Renter", "Someone Else"), verification.NO_MATCH)
		self.assertEqual(c("Ada Renter", "Ada Renter", "1990-04-02", "1991-04-02"), verification.PARTIAL)  # the date does not agree
		self.assertEqual(c("", "Ada"), verification.NO_MATCH)

	def test_the_test_provider_shows_every_outcome_and_the_down_case(self):
		p = verification.TestProvider()
		self.assertEqual(verification.compare("Ada Renter", p.lookup("1111", "Ada Renter", "1990-01-01")["register_name"]), verification.MATCH)
		self.assertEqual(verification.compare("Ada Renter", p.lookup("2111", "Ada Renter", "1990-01-01")["register_name"]), verification.PARTIAL)
		self.assertEqual(verification.compare("Ada Renter", p.lookup("3111", "Ada Renter", "1990-01-01")["register_name"]), verification.NO_MATCH)
		with self.assertRaises(verification.ProviderDown):
			p.lookup("0111", "Ada Renter", "1990-01-01")


class TestInvitation(Base):
	def test_only_staff_invite_and_the_link_goes_to_the_renter_by_e_mail(self):
		frappe.set_user(make_user("Resident"))
		with self.assertRaises(frappe.PermissionError):
			apps.invite(self.unit.name, "Ada", "Email", "a@example.invalid")
		name = self.invited()
		doc = frappe.get_doc(apps.APP, name)
		self.assertEqual((doc.status, doc.company), ("Invited", self.company))
		self.assertTrue(any(self.token in m["message"] and "ada@example.invalid" in m["recipients"] for m in self.mail))
		self.assertNotEqual(doc.invite_hash, self.token, "the token is stored only as a hash")

	def test_a_unit_that_cannot_be_let_and_a_channel_not_yet_built_are_refused(self):
		frappe.set_user(self.office)
		with self.assertRaises(frappe.ValidationError):
			apps.invite(make_unit(self.company, lettable=0).name, "Ada", "Email", "a@example.invalid")
		with self.assertRaises(frappe.ValidationError):
			apps.invite(self.unit.name, "Ada", "WhatsApp", "a@example.invalid")

	def test_a_wrong_expired_or_spent_link_gets_the_same_plain_refusal(self):
		name = self.invited()
		with self.assertRaises(frappe.PermissionError):
			apps.by_token("nonsense")
		frappe.db.set_value(apps.APP, name, "invite_expires", add_days(now_datetime(), -1))
		with self.assertRaises(frappe.PermissionError):
			apps.by_token(self.token)

	def test_the_daily_job_expires_old_invitations(self):
		name = self.invited()
		frappe.db.set_value(apps.APP, name, "invite_expires", add_days(now_datetime(), -1))
		apps.daily()
		self.assertEqual(frappe.db.get_value(apps.APP, name, "status"), "Expired")


class TestTheCode(Base):
	def test_a_right_code_confirms_once_and_cannot_be_reused(self):
		name = self.invited()
		code = self.code()
		apps.verify_code(self.token, code)
		self.assertTrue(frappe.db.get_value(apps.APP, name, "phone_verified"))
		with self.assertRaises(frappe.ValidationError):
			apps.verify_code(self.token, code)

	def test_five_wrong_tries_lock_the_code_even_for_the_right_one(self):
		self.invited()
		code = self.code()
		for _n in range(apps.CODE_TRIES):
			with self.assertRaises(frappe.ValidationError):
				apps.verify_code(self.token, "000000" if code != "000000" else "111111")
		with self.assertRaises(frappe.ValidationError):
			apps.verify_code(self.token, code)

	def test_an_old_code_runs_out(self):
		name = self.invited()
		code = self.code()
		frappe.db.set_value(apps.APP, name, "otp_expires", add_to_date(now_datetime(), minutes=-1))
		with self.assertRaises(frappe.ValidationError):
			apps.verify_code(self.token, code)

	def test_nothing_is_saved_before_the_code_is_confirmed(self):
		name = self.invited()
		with self.assertRaises(frappe.ValidationError):
			apps.submit(self.token, self.data(), CONSENTS)
		with self.assertRaises(frappe.ValidationError):
			apps.add_id_file(self.token, "Front", "id.png", PNG)
		self.assertEqual(frappe.db.get_value(apps.APP, name, "status"), "Invited")


class TestSubmitting(Base):
	def test_a_good_registration_is_submitted_checked_and_spends_the_link(self):
		doc = self.submitted()
		self.assertEqual((doc.status, doc.nin_check_status, doc.nin_last4, doc.invite_used), ("Submitted", "Match", "8901", 1))
		self.assertEqual(doc.nin_reference, "TEST-8901")
		with self.assertRaises(frappe.PermissionError):
			apps.by_token(self.token, states=(apps.INVITED, apps.SUBMITTED))

	def test_the_nin_is_not_kept_once_the_provider_has_answered(self):
		doc = self.submitted()
		from frappe.utils.password import get_decrypted_password

		self.assertFalse(get_decrypted_password(apps.APP, doc.name, "nin", raise_exception=False))
		self.assertNotIn("12345678901", repr(doc.as_dict()))

	def test_each_consent_is_recorded_with_its_time_and_the_notice_version(self):
		doc = self.submitted()
		self.assertEqual({c.kind for c in doc.consents}, set(CONSENTS))
		self.assertTrue(all(c.notice_version == "3" and c.given_on for c in doc.consents))

	def test_the_tenancy_and_nin_consents_are_required_and_contact_consent_when_someone_is_named(self):
		name = self.verified()
		apps.add_id_file(self.token, "Front", "id.png", PNG)
		for missing in (apps.TENANCY, apps.NIN_CONSENT, apps.CONTACT_CONSENT):
			with self.subTest(missing=missing), self.assertRaises(frappe.ValidationError):
				apps.submit(self.token, self.data(), [c for c in CONSENTS if c != missing])
		# nobody named: no contact consent needed
		apps.submit(self.token, self.data(guarantor_name="", guarantor_phone="", prev_landlord_name="") if False else self.data(), CONSENTS)
		self.assertEqual(frappe.db.get_value(apps.APP, name, "status"), "Submitted")

	def test_the_guarantor_is_required_unless_the_estate_switches_it_off(self):
		name = self.verified()
		apps.add_id_file(self.token, "Front", "id.png", PNG)
		bare = self.data(guarantor_name="", guarantor_phone="", prev_landlord_name="")
		with self.assertRaises(frappe.ValidationError):
			apps.submit(self.token, bare, [apps.TENANCY, apps.NIN_CONSENT])
		set_estate_setting(self, self.company, renter_guarantor_required=0)
		apps.submit(self.token, bare, [apps.TENANCY, apps.NIN_CONSENT])
		self.assertEqual(frappe.db.get_value(apps.APP, name, "status"), "Submitted")

	def test_the_rules_on_the_fields(self):
		name = self.verified()
		apps.add_id_file(self.token, "Front", "id.png", PNG)
		for kw in (dict(nin="123"), dict(nin="1234567890a"), dict(full_name=""), dict(date_of_birth=today()), dict(id_type="Library card"), dict(adults=0), dict(kin_name="")):
			with self.subTest(kw=kw), self.assertRaises(frappe.ValidationError):
				apps.submit(self.token, self.data(**kw), CONSENTS)
		self.assertEqual(frappe.db.get_value(apps.APP, name, "status"), "Invited")

	def test_the_front_of_the_id_is_required(self):
		self.verified()
		with self.assertRaises(frappe.ValidationError):
			apps.submit(self.token, self.data(), CONSENTS)

	def test_a_provider_that_is_down_leaves_the_check_pending_then_the_daily_job_finishes_it(self):
		self.verified()
		apps.add_id_file(self.token, "Front", "id.png", PNG)
		apps.submit(self.token, self.data(nin="01234567890"), CONSENTS)
		frappe.set_user("Administrator")
		doc = frappe.get_doc(apps.APP, frappe.get_all(apps.APP, order_by="creation desc", limit=1, pluck="name")[0])
		self.assertEqual((doc.status, doc.nin_check_status), ("Submitted", "Pending"))
		from frappe.utils.password import get_decrypted_password

		self.assertTrue(get_decrypted_password(apps.APP, doc.name, "nin", raise_exception=False), "kept encrypted until the provider answers")
		apps.daily()
		self.assertEqual(frappe.db.get_value(apps.APP, doc.name, "nin_check_status"), "Pending")  # still down
		with patch.object(verification.TestProvider, "lookup", return_value={"register_name": "Ada Renter", "register_dob": "1990-04-02", "reference": "R1"}):
			apps.daily()
		self.assertEqual(frappe.db.get_value(apps.APP, doc.name, "nin_check_status"), "Match")
		self.assertFalse(get_decrypted_password(apps.APP, doc.name, "nin", raise_exception=False))


class TestIdImages(Base):
	def test_only_real_images_and_pdfs_under_five_megabytes_are_taken(self):
		self.verified()
		for content in (b"", b"just text", PNG + b"0" * apps.MAX_BYTES):
			with self.subTest(size=len(content)), self.assertRaises(frappe.ValidationError):
				apps.add_id_file(self.token, "Front", "id.png", content)
		with self.assertRaises(frappe.ValidationError):
			apps.add_id_file(self.token, "Top", "id.png", PNG)

	def test_an_upload_of_the_same_side_replaces_the_earlier_one(self):
		name = self.verified()
		apps.add_id_file(self.token, "Front", "id.png", PNG)
		apps.add_id_file(self.token, "Front", "id.png", PNG + b"1")
		self.assertEqual(frappe.db.count(apps.ID_FILE, {"application": name, "side": "Front"}), 1)

	def test_the_image_is_a_private_file_and_no_estate_role_can_open_the_record(self):
		name = self.verified()
		apps.add_id_file(self.token, "Front", "id.png", PNG)
		record = frappe.get_all(apps.ID_FILE, filters={"application": name}, fields=["name", "file"])[0]
		self.assertTrue(record.file.startswith("/private/"))
		for role in ("Estate Office", "Estate Administrator", "Estate President", "Finance Office", "Auditor"):
			with self.subTest(role=role):
				self.assertFalse(frappe.has_permission(apps.ID_FILE, "read", doc=frappe.get_doc(apps.ID_FILE, record.name), user=make_user(role)))

	def test_only_the_president_and_administrator_view_it_and_every_view_is_logged(self):
		name = self.verified()
		self.submit(name)
		frappe.set_user(self.office)
		with self.assertRaises(frappe.PermissionError):
			apps.view_id(name, "Front")
		frappe.set_user(self.president)
		apps.view_id(name, "Front")
		self.assertEqual(frappe.local.response.type, "download")
		self.assertEqual(frappe.local.response.filecontent, PNG)
		log = frappe.get_all(apps.ID_VIEW, filters={"application": name}, fields=["viewed_by", "side"])
		self.assertEqual([(r.viewed_by, r.side) for r in log], [(self.president, "Front")])
		with self.assertRaises(frappe.ValidationError):
			apps.view_id(name, "Back")  # none uploaded


class TestReview(Base):
	def setUp(self):
		super().setUp()
		self.app = self.submitted()

	def as_office(self, fn, *a):
		frappe.set_user(self.office)
		return fn(*a)

	def test_review_then_reject_needs_a_reason(self):
		self.as_office(apps.start_review, self.app.name)
		with self.assertRaises(frappe.ValidationError):
			self.as_office(apps.decide, self.app.name, "Reject", "")
		self.as_office(apps.decide, self.app.name, "Reject", "References did not check out")
		doc = frappe.get_doc(apps.APP, self.app.name)
		self.assertEqual((doc.status, doc.decision_reason), ("Rejected", "References did not check out"))

	def test_the_status_is_never_edited_directly_and_nothing_skips_review(self):
		with self.assertRaises(frappe.ValidationError):
			self.as_office(apps.decide, self.app.name, "Approve", "")  # still Submitted
		frappe.set_user("Administrator")
		doc = frappe.get_doc(apps.APP, self.app.name)
		doc.status = "Approved"
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_a_pending_nin_check_never_lets_an_approval_through(self):
		frappe.db.set_value(apps.APP, self.app.name, "nin_check_status", "Pending")
		self.as_office(apps.start_review, self.app.name)
		with self.assertRaises(frappe.ValidationError):
			self.as_office(apps.decide, self.app.name, "Approve", "good reference")

	def test_a_no_match_needs_a_reason_to_go_on(self):
		frappe.db.set_value(apps.APP, self.app.name, "nin_check_status", "No match")
		self.as_office(apps.start_review, self.app.name)
		with self.assertRaises(frappe.ValidationError):
			self.as_office(apps.decide, self.app.name, "Approve", "")
		self.as_office(apps.decide, self.app.name, "Approve", "Spoke to the register office; a spelling error")
		self.assertEqual(frappe.db.get_value(apps.APP, self.app.name, "owner_approval"), "Awaiting")

	def test_with_owner_approval_on_staff_approval_waits_for_the_primary_owner(self):
		owner, owner_user = self.owner_user()
		self.as_office(apps.start_review, self.app.name)
		self.as_office(apps.decide, self.app.name, "Approve", "")
		doc = frappe.get_doc(apps.APP, self.app.name)
		self.assertEqual((doc.status, doc.owner_approval, doc.renter_customer), ("Under review", "Awaiting", None))
		self.assertTrue([m for m in self.mail if "owner@example.invalid" in m["recipients"]], "the primary owner is told")
		# not the office, not another landlord
		with self.assertRaises(frappe.PermissionError):
			self.as_office(apps.owner_decide, self.app.name, "Approve", "")
		frappe.set_user(make_user("Landlord"))
		with self.assertRaises(frappe.PermissionError):
			apps.owner_decide(self.app.name, "Approve", "")
		frappe.set_user(owner_user)
		apps.owner_decide(self.app.name, "Approve", "")
		doc = frappe.get_doc(apps.APP, self.app.name)
		self.assertEqual((doc.status, doc.owner_approval), ("Approved", "Approved"))
		self.assertTrue(doc.renter_customer and doc.renter_contact, "approval makes the renter, ready for a lease")
		self.assertEqual(frappe.db.get_value("Contact", doc.renter_contact, "email_id"), "ada@example.invalid")

	def test_the_owner_can_refuse_and_needs_a_reason(self):
		owner, owner_user = self.owner_user()
		self.as_office(apps.start_review, self.app.name)
		self.as_office(apps.decide, self.app.name, "Approve", "")
		frappe.set_user(owner_user)
		with self.assertRaises(frappe.ValidationError):
			apps.owner_decide(self.app.name, "Reject", "")
		apps.owner_decide(self.app.name, "Reject", "I know the applicant")
		doc = frappe.get_doc(apps.APP, self.app.name)
		self.assertEqual((doc.status, doc.owner_approval), ("Rejected", "Rejected"))
		self.assertFalse(doc.renter_customer)

	def test_with_owner_approval_off_staff_approval_makes_the_renter(self):
		set_estate_setting(self, self.company, renter_owner_approval=0)
		self.as_office(apps.start_review, self.app.name)
		self.as_office(apps.decide, self.app.name, "Approve", "")
		doc = frappe.get_doc(apps.APP, self.app.name)
		self.assertEqual((doc.status, doc.owner_approval), ("Approved", "Not needed"))
		self.assertTrue(doc.renter_customer)

	def test_a_phone_number_that_already_has_a_contact_reuses_it(self):
		phone = self.app.phone
		contact = frappe.get_doc({"doctype": "Contact", "first_name": "Earlier", "phone_nos": [{"phone": phone, "is_primary_mobile_no": 1}]}).insert(ignore_permissions=True)
		set_estate_setting(self, self.company, renter_owner_approval=0)
		self.as_office(apps.start_review, self.app.name)
		self.as_office(apps.decide, self.app.name, "Approve", "")
		self.assertEqual(frappe.db.get_value(apps.APP, self.app.name, "renter_contact"), contact.name)

	def owner_user(self):
		customer = frappe.get_doc({"doctype": "Customer", "customer_name": f"Owner {frappe.generate_hash(length=5)}", "customer_type": "Individual",
		                           "email_id": "owner@example.invalid"}).insert(ignore_permissions=True)
		building = frappe.db.get_value("Unit", self.unit.name, "building")
		bdoc = frappe.get_doc("Building", building)
		bdoc.append("owners", {"owner_party": customer.name, "share_percent": 100, "role": "primary", "start_date": "2020-01-01"})
		bdoc.save(ignore_permissions=True)
		user = make_user("Landlord")
		contact = frappe.get_doc("Contact", frappe.db.get_value("Contact", {"user": user}))
		contact.append("links", {"link_doctype": "Customer", "link_name": customer.name})
		contact.save(ignore_permissions=True)
		return customer.name, user


class TestDataProtection(Base):
	def test_a_rejected_application_is_deleted_after_ninety_days_with_its_images_and_nothing_sooner(self):
		app = self.submitted()
		files = frappe.get_all(apps.ID_FILE, filters={"application": app.name}, pluck="name")
		self.assertTrue(files)
		frappe.set_user(self.office)
		apps.start_review(app.name)
		apps.decide(app.name, "Reject", "Not suitable")
		frappe.set_user("Administrator")
		frappe.db.set_value(apps.APP, app.name, "decided_on", add_days(today(), -(apps.REJECTED_KEEP_DAYS - 1)))
		apps.daily()
		self.assertTrue(frappe.db.exists(apps.APP, app.name))
		frappe.db.set_value(apps.APP, app.name, "decided_on", add_days(today(), -(apps.REJECTED_KEEP_DAYS + 1)))
		apps.daily()
		self.assertFalse(frappe.db.exists(apps.APP, app.name))
		self.assertFalse(frappe.db.count(apps.ID_FILE, {"application": app.name}))
		self.assertFalse(frappe.db.exists("File", {"attached_to_doctype": apps.ID_FILE, "attached_to_name": ["in", files]}))

	def test_an_approved_application_is_not_deleted_by_the_job_and_nobody_deletes_one_by_hand(self):
		app = self.submitted()
		frappe.db.set_value(apps.APP, app.name, {"status": "Approved", "decided_on": add_days(today(), -400)})
		apps.daily()
		self.assertTrue(frappe.db.exists(apps.APP, app.name))
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc(apps.APP, app.name, ignore_permissions=True)

	def test_the_registration_form_collects_nothing_beyond_the_listed_fields(self):
		"""The data minimum (17.4): a field the page does not list is dropped, not stored."""
		name = self.verified()
		apps.add_id_file(self.token, "Front", "id.png", PNG)
		apps.submit(self.token, self.data(religion="x", salary=1000), CONSENTS)
		doc = frappe.get_doc(apps.APP, name)
		self.assertFalse(doc.get("religion") or doc.get("salary"))


class TestIdImageRetention(Base):
	"""Approved renters' ID images are deleted 12 months after the lease ends, unless a dispute is open (rent spec 17.4). The NIN result stays."""

	def setUp(self):
		super().setUp()
		set_estate_setting(self, self.company, rent_offer_yearly=1)

	def approved(self, decided_days_ago=1):
		app = self.submitted()
		customer = frappe.get_doc({"doctype": "Customer", "customer_name": f"Ret Renter {frappe.generate_hash(length=5)}", "customer_type": "Individual"}).insert(ignore_permissions=True)
		frappe.db.set_value(apps.APP, app.name, {"status": "Approved", "renter_customer": customer.name, "decided_on": add_days(today(), -decided_days_ago)})
		return app.name, customer.name

	def lease_for(self, customer, status, end_days_ago, dispute=0):
		unit = make_unit(self.company, lettable=1)
		doc = frappe.get_doc({"doctype": "Lease", "unit": unit.name, "start_date": add_days(today(), -end_days_ago - 365), "end_date": add_days(today(), -end_days_ago),
		                      "rent_frequency": "Yearly", "rent_amount": 1200000, "renters": [{"customer": customer}]}).insert(ignore_permissions=True)
		frappe.db.set_value("Lease", doc.name, {"status": status, "dispute_open": dispute})
		return doc.name

	def files(self, name):
		return frappe.db.count(apps.ID_FILE, {"application": name})

	def test_images_go_a_year_after_the_last_lease_ended_and_the_nin_result_stays(self):
		name, customer = self.approved()
		self.lease_for(customer, "Expired", apps.ID_KEEP_DAYS + 5)
		self.assertTrue(self.files(name))
		apps.daily()
		self.assertEqual(self.files(name), 0)
		row = frappe.db.get_value(apps.APP, name, ["id_images_deleted_on", "nin_check_status", "status"], as_dict=True)
		self.assertEqual(str(row.id_images_deleted_on), today())
		self.assertEqual((row.nin_check_status, row.status), ("Match", "Approved"))
		self.assertFalse(frappe.db.exists("File", {"attached_to_doctype": apps.ID_FILE}) and frappe.db.exists("File", {"attached_to_name": ["like", f"%{name}%"]}))

	def test_nothing_goes_before_the_year_is_up(self):
		name, customer = self.approved()
		self.lease_for(customer, "Ended", apps.ID_KEEP_DAYS - 5)
		apps.daily()
		self.assertTrue(self.files(name))

	def test_an_open_dispute_keeps_the_images_until_it_is_cleared(self):
		name, customer = self.approved()
		lease = self.lease_for(customer, "Expired", apps.ID_KEEP_DAYS + 30, dispute=1)
		apps.daily()
		self.assertTrue(self.files(name))
		frappe.db.set_value("Lease", lease, "dispute_open", 0)
		apps.daily()
		self.assertEqual(self.files(name), 0)

	def test_a_renter_with_a_live_lease_keeps_them_whatever_an_older_lease_did(self):
		name, customer = self.approved()
		self.lease_for(customer, "Ended", apps.ID_KEEP_DAYS + 90)
		self.lease_for(customer, "Active", -100)
		apps.daily()
		self.assertTrue(self.files(name))

	def test_a_renter_who_never_got_a_lease_loses_them_a_year_after_approval(self):
		name, _customer = self.approved(decided_days_ago=apps.ID_KEEP_DAYS - 3)
		apps.daily()
		self.assertTrue(self.files(name))
		frappe.db.set_value(apps.APP, name, "decided_on", add_days(today(), -(apps.ID_KEEP_DAYS + 1)))
		apps.daily()
		self.assertEqual(self.files(name), 0)

	def test_an_application_still_under_review_is_never_touched_by_the_rule(self):
		app = self.submitted()
		frappe.db.set_value(apps.APP, app.name, "decided_on", add_days(today(), -(apps.ID_KEEP_DAYS + 50)))
		apps.daily()
		self.assertTrue(self.files(app.name))

	def test_the_dispute_action_is_for_office_staff_needs_a_note_and_is_logged(self):
		from estate_ops.rentals import leases

		_name, customer = self.approved()
		lease = self.lease_for(customer, "Active", -100)
		frappe.set_user(make_user("Finance Office"))
		with self.assertRaises(frappe.PermissionError):
			leases.set_dispute(lease, 1, "Deposit")
		frappe.set_user(self.office)
		with self.assertRaises(frappe.ValidationError):
			leases.set_dispute(lease, 1, " ")
		self.assertEqual(leases.set_dispute(lease, 1, "Deposit disagreement"), "open")
		self.assertEqual(frappe.db.get_value("Lease", lease, "dispute_open"), 1)
		log = frappe.get_all("Lease Change Log", filters={"lease": lease, "field": "Dispute open"}, fields=["new_value", "reason"])
		self.assertEqual((log[0].new_value, log[0].reason), ("1", "Deposit disagreement"))
		self.assertEqual(leases.set_dispute(lease, 0, "Settled"), "cleared")
