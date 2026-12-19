"""Announcements and banners (spec addendum: announcements), N-01 to N-40."""

import csv
import io
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_to_date, now_datetime, today

from estate_ops.announcements import audience, board, links, service, tags
from estate_ops.estate_ops.report.announcement_reach import announcement_reach
from estate_ops.utils.estate_test_fixtures import add_occupant, make_company, make_contact, make_customer, make_unit, set_estate_setting, unique_phone
from estate_ops.utils.redact import redact
from estate_ops.whatsapp import notify
from estate_ops.whatsapp.contacts import normalize_phone

COMPANY = "Announcements Test Co"
CLIENT = "estate_ops.whatsapp.client."


class Base(IntegrationTestCase):
	def setUp(self):
		make_company(COMPANY)
		self.company = COMPANY
		if not frappe.db.exists("Estate Settings", COMPANY):
			frappe.get_doc({"doctype": "Estate Settings", "company": COMPANY}).insert(ignore_permissions=True)
		set_estate_setting(self, COMPANY, notifications_enabled=1, wa_template_new_notice="kingsbay_new_notice", announcement_requires_approval=1,
			announcement_batch_per_minute=60, enable_landlord_portal=1, lifecycle_change_reason="Test")
		if frappe.db.exists("WhatsApp Template Status", "kingsbay_new_notice"):
			frappe.db.set_value("WhatsApp Template Status", "kingsbay_new_notice", {"status": "APPROVED", "category": "UTILITY"})
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)
		self.window = self.start(patch.object(notify, "in_session_window", return_value=False))
		self.template = self.start(patch(CLIENT + "send_template_message", side_effect=self.sent))
		self.link = self.start(patch(CLIENT + "send_link_message", side_effect=self.sent))
		self.mail = self.start(patch.object(frappe, "sendmail"))
		self.n = 0
		self.owner = make_customer(f"Owner {self.tag()}")
		self.landlord = self.contact("Lola Landlord", verified_occupant=False)
		self.unit = make_unit(COMPANY, unit_type="Standalone", building_type="Standalone", owner_customer=self.owner.name, owner_contact=self.landlord)
		self.resident = self.occupant(self.unit, "Rita Resident", "Primary Resident", primary=1)
		self.member = self.occupant(self.unit, "Manny Member", "Household")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def start(self, patcher):
		mock = patcher.start()
		self.addCleanup(patcher.stop)
		return mock

	def sent(self, *args, **kwargs):
		self.n += 1
		return {"messages": [{"id": f"wamid.test-{frappe.generate_hash(length=8)}"}]}

	def tag(self):
		return frappe.generate_hash(length=6)

	def contact(self, name, opted=True, phone=None, verified_occupant=True):
		first, last = name.split(" ", 1)
		phone = phone or unique_phone()
		doc = make_contact(f"{first} {last} {self.tag()}", phone)
		if opted:
			frappe.db.set_value("Contact", doc.name, {"whatsapp_optin_number": normalize_phone(doc.mobile_no or phone)})
		return doc.name

	def occupant(self, unit, name, role, primary=0, verified=True, opted=True):
		contact = self.contact(name, opted=opted)
		customer = make_customer(f"{name} {self.tag()}")
		add_occupant(frappe.get_doc("Unit", unit.name), frappe.get_doc("Contact", contact), customer, role=role, is_primary=primary)
		if not opted:
			frappe.db.set_value("Contact", contact, {"whatsapp_optin_number": None, "whatsapp_opted_in_on": None})
		frappe.db.set_value("Unit Occupant", {"parent": unit.name, "contact": contact}, "whatsapp_verified", 1 if verified else 0)
		return contact

	def user(self, role, **extra):
		email = f"ann.{self.tag()}@example.com"
		frappe.get_doc({"doctype": "User", "email": email, "first_name": role, "send_welcome_email": 0, "roles": [{"role": role}], **extra}).insert(ignore_permissions=True)
		return email

	def as_user(self, role):
		extra = {"auditor_expires_on": add_days(today(), 30)} if role == "Auditor" else {}
		email = self.user(role, **extra)
		frappe.set_user(email)
		return email

	def notice(self, rows=None, submit=False, **values):
		doc = frappe.get_doc({"doctype": "Estate Notice", "type": "Announcement", "company": COMPANY, "subject": "Water off", "detail": "<p>Secret body text.</p>",
			"audience": rows if rows is not None else [{"mode": "Include", "audience_group": "Unit", "unit": self.unit.name, "people": "Both"}], **values})
		doc.insert()
		if submit:
			service.submit(doc.name)
		return frappe.get_doc("Estate Notice", doc.name)

	def send(self, **values):
		doc = self.notice(submit=True, **values)
		service.process_due()
		return frappe.get_doc("Estate Notice", doc.name)

	def recipient(self, doc, contact):
		return frappe.db.get_value("Announcement Recipient", {"announcement": doc.name, "contact": contact}, "name")

	def token(self, doc, contact):
		return links.make_token(self.recipient(doc, contact), doc.visible_until)

	def names(self, doc):
		return {p["contact"] for p in audience.resolve(doc)}


class TestAudience(Base):
	def test_n01_tags_are_saved_and_each_change_is_logged_and_only_the_office_may_tag(self):
		tag = frappe.get_doc({"doctype": "Contact Tag", "tag_name": f"Committee {self.tag()}", "company": COMPANY}).insert().name
		people = [self.contact("Tom One"), self.contact("Tia Two"), self.contact("Ted Three")]
		self.assertEqual(tags.bulk_tag(frappe.as_json(people), tag), 3)
		for name in people:
			self.assertEqual([r.tag for r in frappe.get_doc("Contact", name).estate_tags], [tag])
			self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": "Contact", "reference_name": name, "content": ["like", f"%added {tag}%"]}))
		self.as_user("Finance Office")
		with self.assertRaises(frappe.PermissionError):
			tags.bulk_tag(frappe.as_json(people[:1]), tag, 1)

	def test_n02_includes_excludes_and_one_person_once_with_unreachable_shown(self):
		tag = frappe.get_doc({"doctype": "Contact Tag", "tag_name": f"Committee {self.tag()}", "company": COMPANY}).insert().name
		block = frappe.get_doc({"doctype": "Block", "block_name": f"Oba {self.tag()}", "company": COMPANY}).insert(ignore_permissions=True).name
		frappe.db.set_value("Building", self.unit.building, "block", block)
		other = make_unit(COMPANY, unit_type="Flat", building_type="Flats")
		frappe.db.set_value("Building", other.building, "block", block)
		unverified = self.occupant(other, "Una Unverified", "Primary Resident", primary=1, verified=False)
		tags.bulk_tag(frappe.as_json([self.resident]), tag)  # also in the block: one person, one row
		rows = [{"mode": "Include", "audience_group": "Block", "block": block, "people": "Occupants"}, {"mode": "Include", "audience_group": "Tag", "tag": tag}]
		people = audience.resolve(self.notice(rows))
		self.assertEqual(sorted(p["contact"] for p in people), sorted([self.resident, self.member, unverified]))
		self.assertEqual({p["contact"]: p["reachable"] for p in people}[unverified], "Not reachable: unverified")
		rows.append({"mode": "Exclude", "audience_group": "Unit", "unit": self.unit.name, "people": "Both"})
		self.assertEqual(self.names(self.notice(rows)), {unverified})
		out = service.preview(self.notice(rows).name)
		self.assertEqual((out["count"], out["reachable"]), (1, 0))

	def test_n03_an_empty_audience_cannot_be_scheduled(self):
		empty = make_unit(COMPANY, unit_type="Flat", building_type="Flats")
		doc = self.notice([{"mode": "Include", "audience_group": "Unit", "unit": empty.name, "people": "Occupants"}])
		with self.assertRaisesRegex(frappe.ValidationError, "empty"):
			service.submit(doc.name)

	def test_n27_opt_in_and_verification_rules_per_kind_of_person(self):
		unverified = self.occupant(self.unit, "Uma Unverified", "Household", verified=False)
		quiet = self.occupant(self.unit, "Quinn Quiet", "Household", opted=False)
		staff = self.user("Estate Office", mobile_no=unique_phone())
		rows = [{"mode": "Include", "audience_group": "Unit", "unit": self.unit.name, "people": "Both"}, {"mode": "Include", "audience_group": "Staff"}]
		people = audience.resolve(self.notice(rows))
		by = {p["contact"] or p["user"]: p["reachable"] for p in people}
		self.assertEqual(by[unverified], "Not reachable: unverified")
		self.assertEqual(by[quiet], "Not reachable: not opted in")
		self.assertEqual(by[self.landlord], "Yes")  # a landlord needs no verification
		self.assertEqual(by[staff], "Not reachable: not opted in")

	def test_n35_staff_are_reached_by_the_mobile_on_their_account(self):
		with_number, without = self.user("Estate Office", mobile_no=unique_phone()), self.user("Estate Office")
		by = {p["user"]: p["reachable"] for p in audience.resolve(self.notice([{"mode": "Include", "audience_group": "Staff"}]))}
		self.assertEqual(by[without], "Not reachable: no number")
		self.assertNotEqual(by[with_number], "Not reachable: no number")

	def test_former_residents_are_never_included(self):
		frappe.db.set_value("Contact", self.member, "estate_resident_status", "Former Resident")
		self.assertNotIn(self.member, self.names(self.notice()))


class TestLifecycle(Base):
	def test_n04_n05_office_needs_approval_then_it_waits_for_its_time(self):
		office = self.as_user("Estate Office")
		doc = self.notice(send_at=add_to_date(now_datetime(), minutes=10))
		self.assertEqual(service.submit(doc.name), "Pending approval")
		with self.assertRaises(frappe.PermissionError):
			service.approve(doc.name)
		frappe.set_user("Administrator")
		self.as_user("Estate Administrator")
		self.assertEqual(service.approve(doc.name), "Scheduled")
		frappe.set_user("Administrator")
		service.process_due()
		self.template.assert_not_called()
		frappe.db.set_value("Estate Notice", doc.name, "send_at", add_to_date(now_datetime(), minutes=-1))
		service.process_due()
		self.assertEqual(frappe.db.get_value("Estate Notice", doc.name, "status"), "Sent")
		self.assertEqual(self.template.call_count, 3)

	def test_n06_an_edit_after_approval_goes_back_for_approval(self):
		self.as_user("Estate Office")
		doc = self.notice()
		service.submit(doc.name)
		frappe.set_user("Administrator")
		service.approve(doc.name)
		office = frappe.db.get_value("Estate Notice", doc.name, "owner")
		frappe.set_user(office)
		edit = frappe.get_doc("Estate Notice", doc.name)
		edit.subject = "Water off on Monday"
		edit.save()
		self.assertEqual(edit.status, "Pending approval")

	def test_n07_cancel_before_sending_sends_nothing(self):
		doc = self.notice(submit=True)
		service.cancel(doc.name)
		service.process_due()
		self.assertEqual(frappe.db.get_value("Estate Notice", doc.name, "status"), "Cancelled")
		self.template.assert_not_called()

	def test_n29_approval_off_the_office_schedules_and_sends(self):
		set_estate_setting(self, COMPANY, announcement_requires_approval=0)
		self.as_user("Estate Office")
		doc = self.notice()
		self.assertEqual(service.submit(doc.name), "Scheduled")

	def test_n34_cancel_withdraw_and_remind_for_the_office(self):
		set_estate_setting(self, COMPANY, announcement_requires_approval=0)
		theirs = self.notice(submit=True)  # another person's
		self.as_user("Estate Office")
		mine = self.send()
		service.send_reminder(mine.name)
		service.withdraw(mine.name, "Wrong date")
		for action in (lambda: service.cancel(theirs.name), lambda: service.withdraw(theirs.name, "x"), lambda: service.send_reminder(theirs.name)):
			with self.assertRaises(frappe.PermissionError):
				action()
		frappe.set_user("Administrator")
		set_estate_setting(self, COMPANY, announcement_requires_approval=1)
		office = self.as_user("Estate Office")
		draft = self.notice()
		with self.assertRaises(frappe.PermissionError):
			service.cancel(draft.name)

	def test_a_sent_notice_cannot_be_edited_or_deleted_and_the_status_cannot_be_set_by_hand(self):
		doc = self.send()
		doc.subject = "Changed"
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be edited"):
			doc.save()
		with self.assertRaisesRegex(frappe.ValidationError, "withdraw"):
			frappe.delete_doc("Estate Notice", doc.name)
		draft = self.notice()
		draft.status = "Sent"
		with self.assertRaisesRegex(frappe.ValidationError, "buttons"):
			draft.save()

	def test_n36_n37_type_is_required_and_an_audience_is_required_to_publish(self):
		with self.assertRaises(frappe.MandatoryError):
			frappe.get_doc({"doctype": "Estate Notice", "company": COMPANY, "subject": "x", "detail": "y"}).insert()
		doc = self.notice([])
		with self.assertRaisesRegex(frappe.ValidationError, "audience"):
			service.submit(doc.name)
		self.assertEqual(frappe.db.get_value("Estate Notice", doc.name, "status"), "Draft")

	def test_scripts_and_media_are_removed_from_the_body_and_the_title_is_limited(self):
		doc = self.notice(detail='<p onclick="x()">Hi <script>alert(1)</script><img src="x"><iframe src="y"></iframe></p>')
		for part in ("<script", "<img", "<iframe", "onclick"):
			self.assertNotIn(part, doc.detail)
		with self.assertRaisesRegex(frappe.ValidationError, "80"):
			self.notice(subject="x" * 81)


class TestSendingAndReading(Base):
	def test_n08_n09_inside_the_window_a_link_message_outside_the_template(self):
		self.window.side_effect = lambda contact: contact == self.resident
		doc = self.send()
		((to, body, label, url), _), = self.link.call_args_list
		self.assertIn("/n/", url)
		self.assertNotIn("Secret body", body)
		self.assertEqual(self.template.call_count, 2)
		args, kwargs = self.template.call_args
		self.assertEqual(args[1], "kingsbay_new_notice")
		self.assertEqual(args[2], ["Water off"])
		self.assertEqual(len(kwargs["button_params"]), 1)

	def test_n10_an_unapproved_template_sends_nothing_outside_the_window(self):
		set_estate_setting(self, COMPANY, wa_template_new_notice="")
		doc = self.send()
		self.template.assert_not_called()
		self.assertEqual(frappe.db.get_value("Announcement Recipient", self.recipient(doc, self.resident), "whatsapp_status"), service.WAITING)

	def test_n24_a_marketing_template_is_never_sent(self):
		if not frappe.db.exists("WhatsApp Template Status", "kingsbay_new_notice"):  # other test modules clear the rows
			from estate_ops.whatsapp import template_api

			template_api.ensure_rows()
		frappe.db.set_value("WhatsApp Template Status", "kingsbay_new_notice", "category", "MARKETING")
		doc = self.send()
		self.template.assert_not_called()
		self.assertEqual(frappe.db.get_value("Announcement Recipient", self.recipient(doc, self.resident), "whatsapp_status"), service.MARKETING)

	def test_n28_important_notices_say_so_in_the_title(self):
		self.send(priority="Important")
		self.assertEqual(self.template.call_args.args[2], ["IMPORTANT: Water off"])

	def test_n11_the_link_opens_the_notice_records_it_and_makes_no_session(self):
		doc = self.send()
		token = self.token(doc, self.resident)
		frappe.set_user("Guest")
		state, recipient, notice = board.by_token(token)
		shown = board.view(recipient, notice, token=token)
		self.assertEqual((state, shown["title"]), ("ok", "Water off"))
		self.assertEqual(frappe.session.user, "Guest")
		row = frappe.db.get_value("Announcement Recipient", recipient, ["first_opened", "open_count"], as_dict=True)
		self.assertTrue(row.first_opened and row.open_count == 1)

	def test_n12_n13_a_changed_or_foreign_token_opens_nothing(self):
		doc = self.send()
		token = self.token(doc, self.resident)
		bad = token[:-1] + ("A" if token[-1] != "A" else "B")
		self.assertEqual(board.by_token(bad), ("invalid", None, None))
		other = self.notice(submit=False, subject="Another")
		frappe.set_user("Guest")
		self.assertIsNone(board.own_recipient(other.name))
		with self.assertRaises(frappe.PermissionError):
			board.attachment(0, notice=other.name)
		payload, signature = token.split(".")
		forged = f"{payload[:-2]}AA.{signature}"
		self.assertNotEqual(board.by_token(forged)[0], "ok")

	def test_n14_the_logged_in_page_lists_only_their_own_important_first_and_clears_unread(self):
		login = self.user("Customer", user_type="Website User")
		frappe.db.set_value("Contact", self.resident, "user", login)
		plain = self.send(subject="Plain")
		important = self.send(subject="Urgent", priority="Important")
		other = make_unit(COMPANY, unit_type="Flat", building_type="Flats")
		self.occupant(other, "Olga Other", "Primary Resident", primary=1)
		self.send(subject="Not for Rita", rows=[{"mode": "Include", "audience_group": "Unit", "unit": other.name, "people": "Occupants"}])
		self.assertEqual([x["title"] for x in board.listing(login)], ["Urgent", "Plain"])
		self.assertEqual(board.unread(login), 2)
		frappe.set_user(login)
		board.view(*board.own_recipient(important.name))
		self.assertEqual(board.unread(login), 1)

	def test_n15_acknowledging(self):
		doc = self.send(ask_acknowledgement=1)
		token = self.token(doc, self.resident)
		frappe.set_user("Guest")
		board.acknowledge(token=token)
		self.assertTrue(frappe.db.get_value("Announcement Recipient", self.recipient(doc, self.resident), "acknowledged_on"))
		self.assertEqual(frappe.local.response["location"], f"/n/{token}")

	def test_n16_n17_reminders_go_once_to_those_who_have_not_opened(self):
		doc = self.send(reminder_days=2)
		board.mark_opened(self.recipient(doc, self.resident))
		self.template.reset_mock()
		service.send_due_reminders()
		self.template.assert_not_called()  # not due yet
		frappe.db.set_value("Estate Notice", doc.name, "posted_on", add_days(now_datetime(), -3))
		service.send_due_reminders()
		service.send_due_reminders()
		self.assertEqual(self.template.call_count, 2)  # the landlord and the household member, once
		self.assertFalse(frappe.db.get_value("Announcement Recipient", self.recipient(doc, self.resident), "reminder_sent_on"))
		service.send_reminder(doc.name)
		with self.assertRaisesRegex(frappe.ValidationError, "already"):
			service.send_reminder(doc.name)

	def test_n18_withdrawing_takes_it_off_the_board(self):
		doc = self.send()
		token = self.token(doc, self.resident)
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			service.withdraw(doc.name, " ")
		service.withdraw(doc.name, "Wrong date")
		self.assertEqual(board.by_token(token)[0], "withdrawn")
		self.assertTrue(frappe.db.exists("Comment", {"reference_name": doc.name, "content": ["like", "%Wrong date%"]}))

	def test_n19_the_tracker_counts_and_the_export(self):
		doc = self.send(ask_acknowledgement=1)
		row = self.recipient(doc, self.resident)
		board.mark_opened(row)
		frappe.db.set_value("Announcement Recipient", row, "acknowledged_on", now_datetime())
		frappe.db.set_value("Estate Notification Log", {"message_id": frappe.db.get_value("Announcement Recipient", row, "message_id")}, "delivery_status", "delivered")
		self.assertEqual(service.tracker(doc.name), {"recipients": 3, "reachable": 3, "delivered": 1, "opened": 1, "acknowledged": 1, "failed": 0})
		service.export_not_opened(doc.name)
		rows = list(csv.reader(io.StringIO(frappe.response.filecontent)))
		self.assertEqual(len(rows), 3)  # header, the landlord, the member
		(line,) = [r for r in announcement_reach.execute()[1] if r["title"] == "Water off" and r["recipients"] == 3][:1]
		self.assertEqual(line["opened"], 33.3)

	def test_n20_the_log_keeps_the_token_redacted(self):
		self.window.return_value = True
		doc = self.send()
		details = frappe.get_all("Estate Notification Log", filters={"template_key": "new_notice", "reference_name": ["like", f"{doc.name}:%"]}, pluck="detail")
		self.assertEqual(len(details), 3)
		for detail in details:
			self.assertIn("/n/…", detail)
		self.assertNotIn(self.token(doc, self.resident), " ".join(details))
		self.assertEqual(redact(details[0]), details[0])

	def test_n21_after_visible_until_it_leaves_the_board_but_stays_in_the_tracker(self):
		doc = self.send()
		frappe.db.set_value("Estate Notice", doc.name, "visible_until", add_days(today(), -1))
		old = links.make_token(self.recipient(doc, self.resident), add_days(today(), -1))
		self.assertEqual(board.by_token(old)[0], "expired")
		self.assertEqual(board.by_token(self.token(doc, self.resident))[0], "expired")
		self.assertEqual(service.tracker(doc.name)["recipients"], 3)

	def test_n25_n26_switch_off_posts_on_the_board_and_nothing_is_sent_then_or_later(self):
		set_estate_setting(self, COMPANY, notifications_enabled=0)
		for contact in (self.resident,):
			frappe.db.set_value("Contact", contact, "email_id", f"rita.{self.tag()}@example.com")
		doc = self.send(also_email=1, reminder_days=1)
		frappe.db.set_value("Estate Notice", doc.name, "posted_on", add_days(now_datetime(), -2))
		service.send_due_reminders()
		self.template.assert_not_called()
		self.mail.assert_not_called()
		self.assertEqual(board.by_token(self.token(doc, self.resident))[0], "ok")
		self.assertTrue(frappe.db.exists("Estate Notification Log", {"template_key": "new_notice", "status": notify.SUPPRESSED, "contact": self.resident}))
		set_estate_setting(self, COMPANY, notifications_enabled=1)
		service.process_due()
		service.send_due_reminders()
		self.template.assert_not_called()

	def test_n33_someone_added_after_sending_gets_nothing(self):
		doc = self.send()
		late = self.occupant(self.unit, "Larry Late", "Household")
		service.process_due()
		self.assertIsNone(self.recipient(doc, late))

	def test_batches_are_limited_and_nothing_is_sent_twice(self):
		set_estate_setting(self, COMPANY, announcement_batch_per_minute=2)
		doc = self.send()
		self.assertEqual((self.template.call_count, doc.status), (2, "Sending"))
		service.process_due()
		service.process_due()
		self.assertEqual(self.template.call_count, 3)
		self.assertEqual(frappe.db.get_value("Estate Notice", doc.name, "status"), "Sent")

	def test_archiving_after_the_retention_period_keeps_the_counts(self):
		doc = self.send()
		frappe.db.set_value("Estate Notice", doc.name, "posted_on", add_days(now_datetime(), -800))
		service.archive_old()
		after = frappe.get_doc("Estate Notice", doc.name)
		self.assertEqual((after.detail, after.subject), ("(archived)", "Water off"))
		self.assertFalse(frappe.db.exists("Announcement Recipient", {"announcement": doc.name}))
		self.assertEqual(service.tracker(doc.name)["recipients"], 3)


class TestAttachments(Base):
	def pdf(self):
		from pypdf import PdfWriter

		writer = PdfWriter()
		writer.add_blank_page(width=200, height=200)
		writer.add_metadata({"/Title": self.tag()})  # each file is different
		out = io.BytesIO()
		writer.write(out)
		return out.getvalue()

	def file(self, name, private=1):
		content = self.pdf() if name.endswith(".pdf") else b"plain text"
		return frappe.get_doc({"doctype": "File", "file_name": f"{self.tag()}-{name}", "content": content, "is_private": private}).insert(ignore_permissions=True)

	def test_only_private_pdf_jpg_png_and_at_most_five(self):
		with self.assertRaisesRegex(frappe.ValidationError, "PDF, JPG or PNG"):
			self.notice(attachments=[{"file": self.file("a.txt").file_url}])
		public = self.file("a.pdf", private=0)
		self.addCleanup(frappe.delete_doc, "File", public.name, force=True, ignore_permissions=True)
		with self.assertRaisesRegex(frappe.ValidationError, "private"):
			self.notice(attachments=[{"file": public.file_url}])
		with self.assertRaisesRegex(frappe.ValidationError, "At most 5"):
			self.notice(attachments=[{"file": self.file(f"{i}.pdf").file_url} for i in range(6)])

	def test_a_file_is_served_only_through_the_token_or_to_its_recipient(self):
		file = self.file("rules.pdf")
		doc = self.notice(attachments=[{"file": file.file_url}])
		frappe.db.set_value("File", file.name, {"attached_to_doctype": "Estate Notice", "attached_to_name": doc.name})
		service.submit(doc.name)
		service.process_due()
		doc = frappe.get_doc("Estate Notice", doc.name)
		token = self.token(doc, self.resident)
		frappe.set_user("Guest")
		board.attachment(0, token=token)
		self.assertTrue(frappe.response.filecontent.startswith(b"%PDF"))
		with self.assertRaises(frappe.PermissionError):
			board.attachment(0, notice=doc.name)  # a guest without the token
		with self.assertRaises(frappe.PermissionError):
			board.attachment(0, token=token[:-2] + "zz")


class TestBannersAndRoles(Base):
	def banner(self):
		return frappe.get_doc({"doctype": "Estate Notice", "type": "Banner", "company": COMPANY, "subject": f"Banner {self.tag()}", "detail": "Hello"}).insert()

	def shown(self):
		return [n.subject for n in notify.recent_notices(COMPANY, limit=50)]

	def test_n31_n38_n39_banners_show_only_while_published_and_drafts_never(self):
		banner, draft = self.banner(), self.notice()
		self.assertNotIn(banner.subject, self.shown())
		self.assertNotIn(draft.subject, self.shown())
		service.publish_banner(banner.name)
		self.assertIn(banner.subject, self.shown())
		self.template.assert_not_called()
		self.mail.assert_not_called()
		service.unpublish_banner(banner.name)
		self.assertNotIn(banner.subject, self.shown())
		self.assertEqual(frappe.db.count("Comment", {"reference_name": banner.name, "content": ["in", ["Published.", "Unpublished."]]}), 2)

	def test_n30_an_old_notice_becomes_a_published_banner(self):
		from estate_ops.patches import existing_notices_are_banners

		banner = self.banner()
		frappe.db.set_value("Estate Notice", banner.name, {"type": "", "status": ""})
		existing_notices_are_banners.execute()
		self.assertIn(banner.subject, self.shown())

	def test_n32_an_announcement_is_seen_only_by_its_recipients(self):
		self.send(subject="Only my unit")
		outsider = self.user("Customer", user_type="Website User")
		self.assertNotIn("Only my unit", self.shown())
		self.assertEqual(board.listing(outsider), [])

	def test_n40_the_estate_office_cannot_create_publish_or_become_a_banner(self):
		banner = self.banner()
		self.as_user("Estate Office")
		with self.assertRaises(frappe.PermissionError):
			self.banner()
		with self.assertRaises(frappe.PermissionError):
			service.publish_banner(banner.name)
		mine = self.notice()
		mine.type = "Banner"
		with self.assertRaises(frappe.PermissionError):
			mine.save()

	def test_n22_accountant_and_auditor_read_sent_announcements_and_counts_only(self):
		doc = self.send()
		draft = self.notice(subject="Draft")
		for role in ("Finance Office", "Auditor"):
			email = self.as_user(role)
			self.assertFalse(frappe.has_permission("Estate Notice", "create", user=email), role)
			self.assertFalse(frappe.has_permission("Announcement Recipient", "read", user=email), role)
			self.assertTrue(frappe.get_doc("Estate Notice", doc.name).has_permission("read"), role)
			self.assertFalse(frappe.get_doc("Estate Notice", draft.name).has_permission("read"), role)
			names = frappe.get_list("Estate Notice", filters={"company": COMPANY}, pluck="name")
			self.assertIn(doc.name, names)
			self.assertNotIn(draft.name, names)
			read = frappe.get_doc("Estate Notice", doc.name)
			read.apply_fieldlevel_read_permissions()
			self.assertFalse(read.get("audience") or read.get("audience_summary"), role)
			self.assertEqual(service.tracker(doc.name)["recipients"], 3)
			for action in (lambda: service.preview(doc.name), lambda: service.export_not_opened(doc.name), lambda: service.send_reminder(doc.name)):
				with self.assertRaises(frappe.PermissionError):
					action()
			frappe.set_user("Administrator")

	def test_only_the_administrator_changes_the_announcement_settings(self):
		"""Estate configuration is the Estate Administrator's (decision log, 1b); the Estate Office cannot change it."""
		self.as_user("Estate Office")
		doc = frappe.get_doc("Estate Settings", COMPANY)
		doc.announcement_requires_approval = 0
		with self.assertRaises(frappe.PermissionError):
			doc.save()
