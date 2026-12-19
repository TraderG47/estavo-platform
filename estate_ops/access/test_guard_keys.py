"""Guard login with one-time keys (browser addendum §2.1 and §3; the G- cases)."""

import re
import secrets
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_to_date, now_datetime, today

from estate_ops.access import gate, gates, guard_admin, guard_keys, service
from estate_ops.utils.estate_test_fixtures import (
	add_occupant, make_company, make_contact, make_customer, make_unit, set_estate_setting, unique_phone,
)
from estate_ops.whatsapp import client, commands, webhook

KEY = re.compile(r"[0-9a-f]{64}")


class GuardBase(IntegrationTestCase):
	def setUp(self):
		self.company = make_company()
		self.switch(1)
		self.ip = f"10.{secrets.randbelow(250)}.{secrets.randbelow(250)}.{secrets.randbelow(250)}"
		self.gate = frappe.get_doc({"doctype": "Gate", "gate_name": f"Main {secrets.token_hex(3)}", "company": self.company}).insert(ignore_permissions=True).name
		self.guards = []
		self.addCleanup(self._clean)
		self.mail = self._patch(frappe, "sendmail")
		self.sid = None

		def log_in(user):
			frappe.set_user(user)
			self.sid = f"sid-{secrets.token_hex(8)}"
			frappe.local.session.sid = self.sid
			return self.sid

		self._patch(guard_keys, "_log_in", side_effect=log_in)
		self.dropped = self._patch(guard_keys, "_drop_browser_session")

	def _patch(self, target, name, **kwargs):
		patcher = patch.object(target, name, **kwargs)
		mock = patcher.start()
		self.addCleanup(patcher.stop)
		return mock

	def _clean(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		for guard, user in [(g.name, frappe.db.get_value("Gate Guard", g.name, "user")) for g in self.guards]:
			for doctype in ("Gate Session", "Gate Key", "Gate Guard Action Log", "WhatsApp Message Log"):
				frappe.db.delete(doctype, {"guard" if doctype != "WhatsApp Message Log" else "gate_guard": guard})
			frappe.db.delete("Gate Guard", {"name": guard})
			if user:
				frappe.db.delete("User", {"name": user})
				frappe.db.delete("Has Role", {"parent": user})
		frappe.db.delete("Gate Guard Action Log", {"guard": ["is", "not set"]})
		frappe.db.delete("Gate", {"name": self.gate})
		frappe.db.commit()

	def switch(self, on, **more):
		set_estate_setting(self, self.company, guard_key_login_enabled=on, **more)

	def guard(self, name="Musa Ahmed", **values):
		frappe.set_user("Administrator")
		doc = frappe.get_doc({"doctype": "Gate Guard", "company": self.company, "full_name": name,
			"whatsapp_number": values.pop("number", None) or unique_phone(), "default_gate": self.gate, **values}).insert(ignore_permissions=True)
		doc.reload()
		self.guards.append(doc)
		return doc

	def ask(self, guard, text="GATE"):
		return guard_keys.handle_message(guard.name, text)[1][0]

	def key(self, guard) -> str:
		reply = self.ask(guard)
		return KEY.search(reply).group(0)

	def redeem(self, key, device="device-1", ip=None, user="Guest"):
		frappe.set_user(user)
		if user == "Guest":
			frappe.local.session.sid = f"guest-{secrets.token_hex(4)}"
		return guard_keys.redeem(key, device, ip or self.ip)

	def expire(self, guard):
		for name in frappe.get_all("Gate Key", filters={"guard": guard.name, "status": "Unused"}, pluck="name"):
			frappe.db.set_value("Gate Key", name, "expires_on", add_to_date(now_datetime(), minutes=-1))
		frappe.db.commit()


class TestRegistration(GuardBase):
	def test_a_new_guard_gets_a_security_gate_only_website_user(self):
		guard = self.guard()
		user = frappe.get_doc("User", guard.user)
		self.assertEqual(user.user_type, "Website User")
		self.assertTrue(guard_keys.guard_only(guard.user))
		self.assertTrue(user.is_placeholder_email)
		self.assertTrue(guard.whatsapp_number.startswith("+234"))
		self.assertFalse(frappe.db.sql("select 1 from `__Auth` where doctype = 'User' and name = %s and fieldname = 'password'", guard.user))
		self.assertEqual(guard.session_hours, 12)

	def test_session_length_is_at_most_seven_days(self):
		self.assertEqual(self.guard(session_length="7 days").session_hours, 168)
		with self.assertRaises(frappe.ValidationError):
			self.guard("Long Shift", session_length="200 hours")

	def test_a_resident_or_landlord_number_is_refused(self):
		phone = unique_phone()
		unit = make_unit(self.company)
		add_occupant(unit, make_contact("Resident", phone), make_customer(), role="Primary Resident")
		with self.assertRaisesRegex(frappe.ValidationError, guard_keys.RESIDENT_NUMBER):
			self.guard(number=phone)

	def test_a_guard_number_cannot_be_given_to_a_resident_by_any_route(self):
		guard = self.guard()
		# ADD on WhatsApp and the portal Household page
		primary = make_contact("Primary", unique_phone())
		customer = make_customer()
		add_occupant(make_unit(self.company), primary, customer, role="Primary Resident")
		_label, parts = commands.dispatch(primary.name, customer.name, f"ADD {guard.whatsapp_number} Sneaky Person")
		self.assertEqual(parts[0], guard_keys.GUARD_NUMBER)
		# onboarding, the desk, imports and change of ownership all save the Unit
		contact = make_contact("Newcomer", guard.whatsapp_number)
		with self.assertRaisesRegex(frappe.ValidationError, "registered as a guard"):
			add_occupant(make_unit(self.company), contact, make_customer(), role="Primary Resident")
		# a resident's number changed to the guard's
		frappe.db.delete("Contact Phone", {"parent": contact.name})
		primary.reload()
		primary.phone_nos[0].phone = guard.whatsapp_number
		with self.assertRaisesRegex(frappe.ValidationError, "registered as a guard"):
			primary.save(ignore_permissions=True)


class TestKeys(GuardBase):
	def test_gate_gives_one_picture_with_the_key_and_stores_only_its_hash(self):
		guard = self.guard()
		reply = self.ask(guard)
		key = KEY.search(reply).group(0)
		for text in ("*Musa A.*", "12 hours", "Key 1 of 3", "works *once*", "Don't share it"):
			self.assertIn(text, reply)
		self.assertTrue(reply.png().startswith(b"\x89PNG"))
		row = frappe.get_all("Gate Key", filters={"guard": guard.name}, fields=["key_hash", "status", "issued_via"])[0]
		self.assertNotEqual(row.key_hash, key)
		self.assertEqual((row.status, row.issued_via), ("Unused", "WhatsApp GATE"))

	def test_one_unused_key_then_three_a_day_then_a_reset_gives_three_again(self):
		guard = self.guard()
		self.key(guard)
		self.assertIn("You already have a key valid until", self.ask(guard))
		for number in (2, 3):
			self.expire(guard)
			self.assertIn(f"Key {number} of 3", self.ask(guard))
		self.expire(guard)
		self.assertEqual(self.ask(guard), guard_keys.LIMIT)
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			guard_admin.reset_key_limit(guard.name, " ")
		guard_admin.reset_key_limit(guard.name, "Dead phone")
		self.assertIn("Key 1 of 3", self.ask(guard))
		log = frappe.get_all("Gate Guard Action Log", filters={"guard": guard.name, "action": "Reset key limit"}, fields=["reason", "done_by"])
		self.assertEqual([(r.reason, r.done_by) for r in log], [("Dead phone", "Administrator")])

	def test_the_count_starts_again_at_midnight(self):
		guard = self.guard()
		for _ in range(3):
			self.expire(guard)
			self.ask(guard)
		for name in frappe.get_all("Gate Key", filters={"guard": guard.name}, pluck="name"):
			frappe.db.set_value("Gate Key", name, {"issued_on": add_days(now_datetime(), -1), "status": "Expired"})
		self.assertIn("Key 1 of 3", self.ask(guard))

	def test_the_desk_follows_the_same_rules_and_shows_no_key_text(self):
		guard = self.guard()
		shown = guard_admin.show_key(guard.name)
		self.assertEqual(set(shown), {"image", "guard"})
		self.assertFalse(KEY.search(shown["image"] + shown["guard"]))
		with self.assertRaisesRegex(frappe.ValidationError, "already have a key"):
			guard_admin.show_key(guard.name)
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			guard_admin.cancel_key(guard.name, "")
		guard_admin.cancel_key(guard.name, "Shown to the wrong person")
		guard_admin.show_key(guard.name)
		self.assertEqual(guard_admin.send_key(guard.name), {"sent": False, "reason": guard_admin.WINDOW_CLOSED})

	def test_only_the_office_of_the_estate_may_act(self):
		guard = self.guard()
		frappe.set_user(guard.user)
		for call in (guard_admin.show_key, guard_admin.guard_status):
			with self.assertRaises(frappe.PermissionError):
				call(guard.name)


class TestRedeem(GuardBase):
	def test_a_key_works_once_and_starts_a_session_of_the_set_length(self):
		guard = self.guard(session_length="24 hours")
		key = self.key(guard)
		result = self.redeem(f"ESTAVO-GATEKEY:{key.upper()}")
		self.assertTrue(result["ok"], result)
		session = frappe.get_doc("Gate Session", result["session"])
		self.assertAlmostEqual((session.ends_on - session.started_on).total_seconds(), 24 * 3600, delta=1)
		self.assertEqual(session.gate, self.gate)
		self.assertEqual(frappe.session.user, guard.user)
		self.assertTrue(frappe.db.get_value("Gate Guard", guard.name, "last_login_on"))
		self.assertIn("You're logged in at the gate until", self.ask(guard))
		again = self.redeem(key, device="device-2")
		self.assertEqual(again["error"], guard_keys.USED)
		self.assertTrue(any("used key" in str(c.kwargs.get("subject", "")) for c in self.mail.call_args_list))

	def test_a_key_expires_after_fifteen_minutes(self):
		guard = self.guard()
		key = self.key(guard)
		self.expire(guard)
		self.assertEqual(self.redeem(key)["error"], guard_keys.EXPIRED)
		self.assertEqual(frappe.db.get_value("Gate Key", {"guard": guard.name}, "status"), "Expired")

	def test_only_the_one_key_in_the_pasted_text_counts(self):
		a, b = secrets.token_hex(32), secrets.token_hex(32)
		self.assertEqual(guard_keys.extract_key(f"gate login. Key: {a}\nUse it by 6. {a}"), a)
		self.assertIsNone(guard_keys.extract_key("no key here"))
		self.assertIsNone(guard_keys.extract_key(f"{a} {b}"))

	def test_wrong_keys_block_the_device_then_the_address(self):
		guard = self.guard()
		for _ in range(10):
			self.assertEqual(self.redeem(secrets.token_hex(32), device="bad")["error"], guard_keys.UNKNOWN)
		self.assertEqual(self.redeem(secrets.token_hex(32), device="bad")["error"], guard_keys.BLOCKED)
		self.assertTrue(self.redeem(self.key(guard), device="another")["ok"])  # same internet address
		for i in range(40):
			self.redeem(secrets.token_hex(32), device=f"changing-{i}")
		self.assertEqual(self.redeem(secrets.token_hex(32), device="fresh")["error"], guard_keys.BLOCKED)

	def test_hand_over_ends_one_session_and_starts_the_other(self):
		musa, ade = self.guard(), self.guard("Ade Bello", session_length="48 hours")
		first = self.redeem(self.key(musa))
		musa_sid = self.sid
		ade_key = self.key(ade)
		spare = secrets.token_hex(32)
		frappe.get_doc({"doctype": "Gate Key", "guard": musa.name, "company": self.company, "status": "Unused", "session_hours": 12,
			"key_hash": __import__("hashlib").sha256(spare.encode()).hexdigest(), "issued_on": now_datetime(),
			"expires_on": add_to_date(now_datetime(), minutes=15)}).insert(ignore_permissions=True)
		frappe.local.session.sid = musa_sid
		frappe.set_user(musa.user)
		frappe.local.session.sid = musa_sid
		self.assertEqual(guard_keys.redeem(spare, "d", self.ip)["error"], guard_keys.ON_DUTY)
		second = guard_keys.redeem(ade_key, "d", self.ip)
		self.assertTrue(second["ok"], second)
		old = frappe.get_doc("Gate Session", first["session"])
		new = frappe.get_doc("Gate Session", second["session"])
		self.assertEqual((old.end_reason, old.handed_over_to, new.taken_over_from), ("Handed over", new.name, old.name))
		self.assertAlmostEqual((new.ends_on - new.started_on).total_seconds(), 48 * 3600, delta=1)
		self.assertEqual(frappe.session.user, ade.user)
		self.expire(musa)
		self.assertIn("Key", self.ask(musa))  # no longer logged in

	def test_hand_over_from_a_staff_login(self):
		guard = self.guard()
		key = self.key(guard)
		staff = f"staff.{secrets.token_hex(4)}@gate-test.example"
		frappe.get_doc({"doctype": "User", "email": staff, "first_name": "Ada", "last_name": "Obi", "send_welcome_email": 0,
			"roles": [{"role": "Estate Administrator"}]}).insert(ignore_permissions=True)
		result = self.redeem(key, user=staff)
		self.assertTrue(result["ok"], result)
		session = frappe.get_doc("Gate Session", result["session"])
		self.assertEqual((session.taken_over_from_user, session.taken_over_from), (staff, None))
		self.dropped.assert_called_once()
		self.assertEqual(gates.guard_label(staff), "Ada O. (Estate Administrator)")
		self.assertEqual(gates.guard_label(guard.user), "Musa A.")


class TestSessionEnds(GuardBase):
	def setUp(self):
		super().setUp()
		self.out = self._patch(guard_keys, "_log_out")

	def logged_in(self):
		guard = self.guard()
		result = self.redeem(self.key(guard))
		return guard, result["session"]

	def test_a_running_session_is_left_alone(self):
		self.logged_in()
		guard_keys.before_request()
		self.out.assert_not_called()

	def test_time_up(self):
		_guard, session = self.logged_in()
		frappe.db.set_value("Gate Session", session, "ends_on", add_to_date(now_datetime(), minutes=-1))
		guard_keys.before_request()
		self.out.assert_called_once_with("Time up")
		self.assertEqual(frappe.db.get_value("Gate Session", session, "end_reason"), "Time up")

	def test_office_ends_it_or_disables_the_guard(self):
		guard, session = self.logged_in()
		frappe.set_user("Administrator")
		guard_admin.end_session(guard.name, "Left early")
		frappe.set_user(guard.user)
		frappe.local.session.sid = self.sid
		guard_keys.before_request()
		self.out.assert_called_once_with("Ended by office")

	def test_a_password_session_of_a_guard_ends_only_while_the_switch_is_on(self):
		guard = self.guard()
		frappe.set_user(guard.user)
		frappe.local.session.sid = "a-password-session"
		guard_keys.before_request()
		self.out.assert_called_once_with("Password session")
		self.out.reset_mock()
		self.switch(0)
		guard_keys.before_request()
		self.out.assert_not_called()

	def test_password_login_is_refused_for_guards_only_while_on(self):
		guard = self.guard()
		manager = MagicMock(user=guard.user)
		with self.assertRaisesRegex(frappe.AuthenticationError, guard_keys.PASSWORD_REFUSED):
			guard_keys.on_login(manager)
		self.assertEqual(guard_keys._is_guard_login_name(guard.user), guard.user)
		guard_keys.on_login(MagicMock(user="Administrator"))
		self.switch(0)
		guard_keys.on_login(manager)
		self.assertIsNone(guard_keys._is_guard_login_name(guard.user))


class TestLifecycle(GuardBase):
	def test_disable_and_re_enable_need_a_reason(self):
		guard = self.guard()
		session = self.redeem(self.key(guard))["session"]
		frappe.set_user("Administrator")
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			guard_admin.disable(guard.name, "")
		guard_admin.disable(guard.name, "Suspended")
		guard.reload()
		self.assertEqual((guard.status, guard.disabled_reason), ("Disabled", "Office"))
		self.assertFalse(frappe.db.get_value("User", guard.user, "enabled"))
		self.assertEqual(frappe.db.get_value("Gate Session", session, "end_reason"), "Guard disabled")
		self.assertEqual(self.ask(guard), guard_keys.DISABLED)
		guard_admin.enable(guard.name, "Back")
		self.assertTrue(frappe.db.get_value("User", guard.user, "enabled"))

	def test_thirty_days_without_a_login_disables(self):
		guard = self.guard()
		long_ago = add_days(now_datetime(), -90)
		frappe.db.set_value("Gate Guard", guard.name, {"registered_on": add_days(now_datetime(), -40), "last_login_on": add_days(now_datetime(), -29)})
		frappe.db.set_value("Estate Settings", self.company, "guard_key_login_enabled_on", long_ago)
		guard_admin.apply_inactivity()
		self.assertEqual(frappe.db.get_value("Gate Guard", guard.name, "status"), "Active")
		frappe.db.set_value("Gate Guard", guard.name, "last_login_on", add_days(now_datetime(), -30))
		# switching key login on restarts the clock
		frappe.db.set_value("Estate Settings", self.company, "guard_key_login_enabled_on", now_datetime())
		guard_admin.apply_inactivity()
		self.assertEqual(frappe.db.get_value("Gate Guard", guard.name, "status"), "Active")
		frappe.db.set_value("Estate Settings", self.company, "guard_key_login_enabled_on", long_ago)
		guard_admin.apply_inactivity()
		self.assertEqual(frappe.db.get_value("Gate Guard", guard.name, ["status", "disabled_reason"]), ("Disabled", "Inactivity"))

	def test_expunge_after_ninety_days_and_delist(self):
		phone = unique_phone()
		guard = self.guard(number=phone)
		guard_admin.disable(guard.name, "Left")
		frappe.db.set_value("Gate Guard", guard.name, "disabled_on", add_days(now_datetime(), -89))
		guard_admin.apply_expunge()
		self.assertEqual(frappe.db.get_value("Gate Guard", guard.name, "status"), "Disabled")
		frappe.db.set_value("Gate Guard", guard.name, "disabled_on", add_days(now_datetime(), -90))
		guard_admin.apply_expunge()
		row = frappe.db.get_value("Gate Guard", guard.name, ["status", "full_name", "whatsapp_number", "phone_key"], as_dict=True)
		self.assertEqual((row.status, row.full_name, row.whatsapp_number, row.phone_key), (guard_keys.FORMER, "Musa A.", None, None))
		self.assertFalse(frappe.db.get_value("User", guard.user, "enabled"))
		self.assertIsNone(guard_keys.guard_with_number(phone))
		again = self.guard(number=phone)  # the number is free again
		session = self.redeem(self.key(again))["session"]
		frappe.set_user("Administrator")
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			guard_admin.delist(again.name, "")
		guard_admin.delist(again.name, "Dismissed")
		self.assertEqual(frappe.db.get_value("Gate Guard", again.name, "status"), guard_keys.FORMER)
		self.assertEqual(frappe.db.get_value("Gate Session", session, "end_reason"), "Guard disabled")

	def test_delisting_a_linked_account_removes_its_address(self):
		email = f"old.guard.{secrets.token_hex(4)}@example.com"
		frappe.get_doc({"doctype": "User", "email": email, "first_name": "Sani", "last_name": "Kano", "send_welcome_email": 0,
			"user_type": "Website User", "roles": [{"role": "Security Gate"}]}).insert(ignore_permissions=True)
		guard = self.guard("Sani Kano", user=email)
		self.assertEqual(guard.user, email)
		guard_admin.delist(guard.name, "Left")
		self.assertFalse(frappe.db.exists("User", email))
		self.assertIn("@guards.", frappe.db.get_value("Gate Guard", guard.name, "user"))

	def test_the_action_log_cannot_be_changed(self):
		guard = self.guard()
		guard_keys.log_action(guard.name, "End session", "x", company=self.company)
		row = frappe.get_doc("Gate Guard Action Log", {"guard": guard.name})
		row.reason = "something else"
		with self.assertRaises(frappe.ValidationError):
			row.save(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			row.delete(ignore_permissions=True)


class TestSwitchOff(GuardBase):
	def test_nothing_changes_while_off(self):
		guard = self.guard()
		self.switch(0)
		self.assertIsNone(guard_keys.guard_for_sender(guard.whatsapp_number))
		with self.assertRaisesRegex(frappe.ValidationError, "switched off"):
			guard_admin.show_key(guard.name)
		frappe.db.set_value("Gate Guard", guard.name, {"registered_on": add_days(now_datetime(), -200)})
		guard_admin.run_daily()
		self.assertEqual(frappe.db.get_value("Gate Guard", guard.name, "status"), "Active")


class TestMessages(GuardBase):
	def process(self, phone, text):
		log = webhook._record_inbound({"id": f"wamid.{frappe.generate_hash()}", "from": phone.lstrip("+"), "type": "text", "text": {"body": text}})
		response = MagicMock()
		response.json.return_value = {"id": "m", "messages": [{"id": f"w{secrets.token_hex(4)}"}]}
		frappe.conf.whatsapp_access_token, frappe.conf.whatsapp_phone_number_id = "t", "1"
		with patch.object(client.requests, "post", return_value=response):
			webhook._process_message(frappe.get_doc("WhatsApp Message Log", log).name)
		return frappe.db.get_value("WhatsApp Message Log", log, ["gate_guard", "reply_body", "message_type", "matched_command"], as_dict=True)

	def test_a_guard_only_ever_gets_the_guard_branch_and_the_log_is_redacted(self):
		guard = self.guard()
		for text in ("CODE x 1h", "BALANCE", "hello"):
			row = self.process(guard.whatsapp_number, text)
			self.assertEqual((row.gate_guard, row.reply_body), (guard.name, guard_keys.ONLY_GATE))
		self.assertEqual(self.process(guard.whatsapp_number, "HELP").reply_body, guard_keys.HELP_TEXT)
		row = self.process(guard.whatsapp_number, "GATE")
		self.assertEqual((row.message_type, row.matched_command), ("Image", "GATE"))
		self.assertFalse(KEY.search(row.reply_body))
		self.assertIn("…", row.reply_body)
		self.assertEqual(guard_admin.send_key.__name__, "send_key")

	def test_an_unregistered_number_learns_nothing_about_gate(self):
		phone = unique_phone()
		row = self.process(phone, "GATE")
		self.addCleanup(frappe.db.delete, "WhatsApp Message Log", {"phone_number": phone})
		self.assertIsNone(row.gate_guard)
		self.assertEqual(row.reply_body, commands.UNREGISTERED_REPLY)


class TestGateUseAndOffice(GuardBase):
	def test_a_check_in_records_the_session(self):
		guard = self.guard()
		unit = make_unit(self.company)
		add_occupant(unit, make_contact("Host", unique_phone()), make_customer(), role="Primary Resident")
		code = service.create_code(unit.name, "Visitor")
		frappe.db.commit()
		session = self.redeem(self.key(guard))["session"]
		self.assertTrue(gate.check_in(code.code, gate=self.gate)["ok"])
		use = frappe.get_doc("Access Code", code.name).uses[0]
		self.assertEqual((use.guard, use.gate_session), (guard.user, session))
		self.assertEqual(gates.guard_label(use.guard), "Musa A.")

	def test_accountant_and_auditor_are_refused(self):
		for role in ("Finance Office", "Auditor"):
			with patch.object(gate.frappe, "get_roles", return_value=[role]):
				with self.assertRaises(frappe.PermissionError):
					gate.lookup("123456")

	def test_summary_is_sent_with_notifications_off(self):
		self.switch(1, notifications_enabled=0)
		guard = self.guard()
		self.key(guard)
		guard_admin.reset_key_limit(guard.name, "Bad signal")
		text = "\n".join(guard_admin.summary_lines(self.company))
		for part in ("Keys issued (1)", "Reset key limit (1)", "Bad signal", "Musa Ahmed"):
			self.assertIn(part, text)
		with patch.object(guard_keys, "office_emails", return_value=["office@gate-test.example"]):
			guard_admin.send_daily_summary()
		self.assertTrue(any("Gate summary" in c.kwargs.get("subject", "") for c in self.mail.call_args_list))

	def test_retention_exports_before_deleting_and_keeps_linked_sessions(self):
		from estate_ops.retention import archive

		guard = self.guard()
		old_free = self.redeem(self.key(guard))["session"]
		guard_keys.end_session(old_free, "End shift")
		used = self.redeem(self.key(guard), device="d2")["session"]
		guard_keys.end_session(used, "End shift")
		for name in (old_free, used):
			frappe.db.set_value("Gate Session", name, "ended_on", add_days(now_datetime(), -400))
		for name in frappe.get_all("Gate Key", filters={"guard": guard.name}, pluck="name"):
			frappe.db.set_value("Gate Key", name, "issued_on", add_days(now_datetime(), -400))
		uploads = []
		linked = frappe.get_doc({"doctype": "Gate Exit Check", "reference": "X", "company": self.company, "result": "Not found",
			"gate_session": used, "checked_on": now_datetime()}).insert(ignore_permissions=True)
		self.addCleanup(frappe.db.delete, "Gate Exit Check", {"name": linked.name})
		frappe.set_user("Administrator")
		cfg = {"age_recipient": "x"}
		with patch.object(archive, "_config", return_value=cfg), patch.object(archive, "encrypt", side_effect=lambda data, _r: data):
			with patch.object(archive, "upload_and_verify", side_effect=frappe.ValidationError("upload failed")):
				with self.assertRaises(frappe.ValidationError):
					guard_admin.purge()
			self.assertTrue(frappe.db.exists("Gate Session", old_free))
			with patch.object(archive, "upload_and_verify", side_effect=lambda key, data: uploads.append((key, data))):
				guard_admin.purge()
		self.assertFalse(frappe.db.exists("Gate Session", old_free))
		self.assertTrue(frappe.db.exists("Gate Session", used))
		import gzip

		exported = b"".join(gzip.decompress(data) for key, data in uploads if "gate-key" in key).decode()
		self.assertIn(guard.name, exported)
		self.assertNotIn("key_hash", exported)

	def test_the_report_of_unregistered_guard_accounts(self):
		from estate_ops.estate_ops.report.guards_without_a_gate_guard_record import guards_without_a_gate_guard_record as report

		email = f"loose.{secrets.token_hex(4)}@example.com"
		frappe.get_doc({"doctype": "User", "email": email, "first_name": "Loose", "send_welcome_email": 0,
			"user_type": "Website User", "roles": [{"role": "Security Gate"}]}).insert(ignore_permissions=True)
		rows = {r["user"]: r for r in report.execute()[1]}
		self.assertEqual(rows[email]["note"], "No number to check")
		guard = self.guard("Loose Guard", user=email)
		self.assertNotIn(email, {r["user"] for r in report.execute()[1]})
		self.assertIn(guard.name, {r["guard"] for r in __import__("estate_ops.estate_ops.report.gate_duty.gate_duty", fromlist=["execute"]).execute()[1]})

	def test_the_session_expiry_cannot_go_below_the_longest_shift(self):
		settings = frappe._dict(session_expiry="24:00")
		with self.assertRaisesRegex(frappe.ValidationError, "168"):
			guard_keys.on_system_settings_validate(settings)
		guard_keys.on_system_settings_validate(frappe._dict(session_expiry="170:00"))
