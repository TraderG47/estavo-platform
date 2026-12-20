"""The admin channel in Frappe (spec 4.3): the channel is trusted only with the secret, and with the rules enforced the admin-only
accounts (Administrator, the Master user, any System Manager or ESTAVO Master) work only on it and are refused like an unknown user
on the public path. Estate users are unaffected on both. The nginx half is checked by ops/check_admin_nginx.sh."""

import os
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import channel, master, roles
from estate_ops.test_roles import make_user

SECRET = "test-channel-secret-0123456789abcdefghij"


class ChannelBase(IntegrationTestCase):
	def setUp(self):
		self.file = tempfile.NamedTemporaryFile("w", suffix=".secret", delete=False)
		self.file.write(SECRET + "\n")
		self.file.close()
		self.addCleanup(os.unlink, self.file.name)
		frappe.local.conf["estavo_channel_secret_file"] = self.file.name
		self.addCleanup(frappe.local.conf.pop, "estavo_channel_secret_file", None)
		self.addCleanup(frappe.local.conf.pop, "estavo_admin_enforce", None)
		self.before = (getattr(frappe.local, "request", None), frappe.local.form_dict, getattr(frappe.local, "response", None),
		               getattr(frappe.local, "login_manager", None))
		self.addCleanup(self.restore)
		master.ensure_master_user()
		self.sm = make_user(["System Manager"])
		self.operator = make_user(["ESTAVO Master"])
		self.estate = make_user([roles.ADMIN])
		frappe.local.session_user = None

	def restore(self):
		"""Put back everything these tests replace on frappe.local: a fake login manager left behind breaks later tests."""
		frappe.local.request, frappe.local.form_dict, response, login_manager = self.before
		for name, value in (("response", response), ("login_manager", login_manager)):
			if value is None:
				if hasattr(frappe.local, name):
					delattr(frappe.local, name)
			else:
				setattr(frappe.local, name, value)
		if hasattr(frappe.local, "logged_out"):
			delattr(frappe.local, "logged_out")
		frappe.local.estavo_on_admin_channel = None
		frappe.set_user("Administrator")

	def request(self, header=None, path="/api/method/login"):
		"""A request as the backend sees it: with the channel header the admin frontend sets, one a client forged, or none."""
		headers = {channel.HEADER: header} if header is not None else {}
		frappe.local.request = SimpleNamespace(path=path, headers=headers, method="POST")
		frappe.local.estavo_on_admin_channel = None

	def public(self):
		self.request()

	def admin(self):
		self.request(SECRET)

	def enforce(self, on=True):
		frappe.local.conf["estavo_admin_enforce"] = 1 if on else 0


class TestTheChannelIsTrustedOnlyWithTheSecret(ChannelBase):
	def test_only_the_exact_secret(self):
		self.request(SECRET)
		self.assertTrue(channel.on_admin_channel())
		for given in (None, "", "wrong", SECRET + "x", SECRET[:-1], SECRET.upper(), " " + SECRET):
			self.request(given)
			with self.subTest(given=given):
				self.assertFalse(channel.on_admin_channel())

	def test_a_forged_value_is_logged_and_is_a_public_request(self):
		self.request("forged-by-a-client")
		with patch("frappe.logger") as logger:
			self.assertFalse(channel.on_admin_channel())
		logger.return_value.warning.assert_called_once()

	def test_without_a_secret_file_there_is_no_admin_channel(self):
		frappe.local.conf["estavo_channel_secret_file"] = self.file.name + ".missing"
		self.request(SECRET)
		self.assertFalse(channel.on_admin_channel())
		with open(self.file.name, "w") as f:  # an empty file is no secret either
			f.write("")
		frappe.local.conf["estavo_channel_secret_file"] = self.file.name
		channel._cache["mtime"] = None
		self.request("")
		self.assertFalse(channel.on_admin_channel())

	def test_no_request_no_channel(self):
		frappe.local.request = None
		self.assertFalse(channel.on_admin_channel())

	def test_the_accounts_that_are_admin_only(self):
		for user in ("Administrator", master.MASTER_USER, self.sm, self.operator):
			self.assertTrue(channel.is_admin_only(user), user)
		for user in (self.estate, "Guest", None):
			self.assertFalse(channel.is_admin_only(user), user)


class TestLogins(ChannelBase):
	def refused(self, user, link=False):
		return master.login_refused(user, link)

	def test_rules_off_nothing_changes(self):
		self.enforce(False)
		for place in (self.public, self.admin):
			place()
			self.assertTrue(self.refused("Administrator"))  # as before the channel existed
			self.assertTrue(self.refused(master.MASTER_USER))
			self.assertFalse(self.refused(master.MASTER_USER, link=True))
			self.assertFalse(self.refused(self.sm))
			self.assertFalse(self.refused(self.estate))

	def test_on_the_public_path_every_admin_only_account_is_refused(self):
		self.enforce()
		self.public()
		for user in ("Administrator", master.MASTER_USER, self.sm, self.operator):
			with self.subTest(user=user):
				self.assertTrue(self.refused(user))
		self.assertTrue(self.refused(master.MASTER_USER, link=True))  # not even through the signed link

	def test_estate_users_are_unaffected_on_both_paths(self):
		self.enforce()
		for place in (self.public, self.admin):
			place()
			self.assertFalse(self.refused(self.estate))
			self.assertFalse(self.refused("nobody@example.com"))

	def test_on_the_admin_channel_they_work(self):
		self.enforce()
		self.admin()
		for user in ("Administrator", self.sm, self.operator):
			with self.subTest(user=user):
				self.assertFalse(self.refused(user))
		self.assertFalse(self.refused(master.MASTER_USER, link=True))  # the signed link
		self.assertTrue(self.refused(master.MASTER_USER))  # the Master has no password: never a password login

	def test_a_forged_header_on_the_public_path_gets_nowhere(self):
		self.enforce()
		self.request("forged-by-a-client")
		for user in ("Administrator", self.sm, master.MASTER_USER):
			self.assertTrue(self.refused(user))
		self.request(SECRET[::-1])
		self.assertTrue(self.refused("Administrator"))

	def test_the_first_guard_refuses_before_the_password_is_checked(self):
		"""LoginManager.authenticate, as for Administrator in 1b, now also for a System Manager on the public path."""
		from frappe.auth import LoginManager

		self.enforce()
		manager = LoginManager.__new__(LoginManager)
		frappe.local.form_dict = frappe._dict(cmd="login")
		frappe.local.response = frappe._dict()
		checked = []
		with patch("frappe.core.doctype.user.user.User.find_by_credentials", side_effect=lambda *a, **k: checked.append(a)):
			self.public()
			for typed in (self.sm, self.operator, "Administrator"):
				with self.subTest(typed=typed), self.assertRaises(frappe.AuthenticationError):
					manager.authenticate(typed, "right-or-wrong")
			self.assertEqual(checked, [])  # the password was never looked at
			self.admin()
			with self.assertRaises(frappe.AuthenticationError):  # on the admin channel it goes on to the password (none matches here)
				manager.authenticate(self.sm, "right-or-wrong")
			self.assertEqual(len(checked), 1)
			self.public()
			with self.assertRaises(frappe.AuthenticationError):
				manager.authenticate(self.estate, "x")
			self.assertEqual(len(checked), 2)  # an estate user always gets Frappe's own check


class TestSessions(ChannelBase):
	def test_a_session_of_an_admin_only_account_is_honoured_only_on_the_admin_channel(self):
		self.enforce()
		for user in ("Administrator", master.MASTER_USER, self.sm, self.operator):
			with self.subTest(user=user):
				self.public()
				self.assertTrue(master.session_refused(user))
				self.admin()
				self.assertFalse(master.session_refused(user))

	def test_an_estate_users_session_is_honoured_on_both(self):
		self.enforce()
		for place in (self.public, self.admin):
			place()
			self.assertFalse(master.session_refused(self.estate))

	def test_a_replayed_session_is_ended_and_refused(self):
		self.enforce()
		self.public()
		frappe.set_user(self.sm)
		frappe.local.login_manager = SimpleNamespace(logout=lambda user=None: setattr(frappe.local, "logged_out", True))
		frappe.local.logged_out = False
		with self.assertRaises(frappe.AuthenticationError):
			master.guard_session()
		self.assertTrue(frappe.local.logged_out)
		self.admin()
		frappe.local.logged_out = False
		master.guard_session()  # on the admin channel it goes on
		self.assertFalse(frappe.local.logged_out)

	def test_the_auth_hook_covers_api_keys(self):
		"""API-key authentication picks the user after before_request: auth_hooks run the same guard."""
		self.enforce()
		self.public()
		frappe.set_user(self.sm)
		frappe.local.login_manager = SimpleNamespace(logout=lambda user=None: None)
		with self.assertRaises(frappe.AuthenticationError):
			master.auth_hook()
		self.assertIn("estate_ops.master.auth_hook", frappe.get_module("estate_ops.hooks").auth_hooks)  # (get_hooks is cached)

	def test_rules_off_only_administrator_is_refused_as_before(self):
		self.enforce(False)
		self.public()
		self.assertTrue(master.session_refused("Administrator"))
		self.assertFalse(master.session_refused(self.sm))


class TestMasterLinks(ChannelBase):
	def enter(self):
		frappe.local.response = frappe._dict()
		with patch.object(master, "_verify", side_effect=master.MasterLinkInvalid("stub")) as verify:
			master.enter("token")
		return verify, dict(frappe.local.response)

	def test_a_master_link_is_refused_on_the_public_path_before_it_is_even_read(self):
		self.enforce()
		self.public()
		verify, response = self.enter()
		verify.assert_not_called()
		self.assertEqual((response.get("http_status_code"), response.get("message")), (404, "Not found"))  # like an invalid link

	def test_on_the_admin_channel_the_link_is_checked(self):
		self.enforce()
		self.admin()
		verify, _ = self.enter()
		verify.assert_called_once()

	def test_rules_off_a_link_works_on_either_path_as_before(self):
		self.enforce(False)
		self.public()
		verify, _ = self.enter()
		verify.assert_called_once()
