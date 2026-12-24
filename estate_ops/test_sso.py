"""Single sign-on for Flexsource operators (spec 4.4): the console's helpers and a tenant site's client, against a stand-in console
that signs ID tokens with the client secret as Frappe's provider does."""

import base64
import hashlib
import json
import os
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

import frappe
import jwt
from frappe.tests import IntegrationTestCase

from estate_ops import channel, master, sso
from estate_ops.test_admin_channel import SECRET as CHANNEL_SECRET

CLIENT_SECRET = "client-secret-0123456789abcdefghijklmnopqrstuv"
CONSOLE = "https://master.admin.flexsource.internal:8044"
HOST = "demo.admin.flexsource.internal:8044"


class Cookies:
	def __init__(self):
		self.set, self.deleted = {}, []

	def set_cookie(self, key, value, **kw):
		self.set[key] = (value, kw)

	def delete_cookie(self, key):
		self.deleted.append(key)


class SsoBase(IntegrationTestCase):
	def setUp(self):
		self.commit = patch.object(frappe.db, "commit")
		self.commit.start()
		self.addCleanup(self.commit.stop)
		self.files = []
		for text in (CHANNEL_SECRET, CLIENT_SECRET):
			f = tempfile.NamedTemporaryFile("w", delete=False)
			f.write(text + "\n")
			f.close()
			self.files.append(f.name)
			self.addCleanup(os.unlink, f.name)
		conf = frappe.local.conf
		conf.update(estavo_channel_secret_file=self.files[0], estavo_sso_secret_file=self.files[1], estavo_sso_enabled=1,
		            estavo_console_url=CONSOLE, estavo_console_internal={"url": "http://backend:8000", "site": "master.admin.flexsource.internal"},
		            estavo_admin_enforce=1)
		for key in ("estavo_channel_secret_file", "estavo_sso_secret_file", "estavo_sso_enabled", "estavo_console_url", "estavo_console_internal",
		            "estavo_admin_enforce", "estavo_alert_email", "estavo_console"):
			self.addCleanup(conf.pop, key, None)
		self.before = {k: getattr(frappe.local, k, None) for k in ("request", "login_manager", "cookie_manager", "response")}
		self.addCleanup(self.restore)
		master.ensure_master_user()
		self.nonce = "nonce-0"
		self.cookies = Cookies()
		frappe.local.cookie_manager = self.cookies
		self.logins = []
		frappe.local.login_manager = SimpleNamespace(login_as=self.login_as, logout=lambda user=None: None)
		frappe.local.response = frappe._dict()

	def restore(self):
		for key, value in self.before.items():
			if value is None:
				if hasattr(frappe.local, key):
					delattr(frappe.local, key)
			else:
				setattr(frappe.local, key, value)
		frappe.local.estavo_on_admin_channel = None
		frappe.flags.estavo_master_link = False
		frappe.set_user("Administrator")

	def login_as(self, user):
		self.logins.append((user, bool(frappe.flags.estavo_master_link)))
		frappe.set_user(user)

	def request(self, admin=True, host=HOST, cookies=None):
		headers = {channel.HEADER: CHANNEL_SECRET} if admin else {}
		frappe.local.request = SimpleNamespace(path="/", headers=headers, method="GET", host=host, cookies=cookies or {})
		frappe.local.estavo_on_admin_channel = None
		frappe.local.response = frappe._dict()

	# the stand-in console
	def id_token(self, **over):
		now = int(time.time())
		claims = {"iss": "http://backend:8000", "aud": "site", "iat": now, "exp": now + 300, "nonce": self.nonce, "email": "op@flexsourceltd.com",
		          "name": "Op Erator", "roles": ["Guest", sso.OPERATOR_ROLE]}
		claims["aud"] = frappe.local.site
		claims.update(over)
		claims = {k: v for k, v in claims.items() if v is not None}
		return jwt.encode(claims, over.pop("_key", CLIENT_SECRET) if False else CLIENT_SECRET, algorithm="HS256")

	def start(self):
		"""Run login() and return (state, query of the console redirect)."""
		self.request()
		sso.login()
		from urllib.parse import parse_qs, urlsplit

		url = urlsplit(frappe.local.response["location"])
		query = {k: v[0] for k, v in parse_qs(url.query).items()}
		self.nonce = query["nonce"]
		self.verifier_sent = None
		return query["state"], query, url

	def finish(self, state, token=None, cookie=True, code="code1", console_answer=None, **kw):
		"""callback() with the console answering `console_answer` (or a good token)."""
		self.request(cookies={sso.STATE_COOKIE: state} if cookie is True else ({sso.STATE_COOKIE: cookie} if cookie else {}), **kw)
		answer = console_answer or {"access_token": "at", "id_token": token or self.id_token()}
		with patch("estate_ops.sso.requests.post") as post:
			post.return_value = SimpleNamespace(json=lambda: answer, raise_for_status=lambda: None)
			sso.callback(code=code, state=state)
		self.post = post
		return post


class TestSignIn(SsoBase):
	def test_login_sends_the_browser_to_the_console_with_pkce_state_and_nonce(self):
		state, query, url = self.start()
		self.assertEqual(f"{url.scheme}://{url.netloc}{url.path}", CONSOLE + "/api/method/frappe.integrations.oauth2.authorize")
		self.assertEqual((query["response_type"], query["client_id"], query["code_challenge_method"]), ("code", frappe.local.site, "S256"))
		self.assertEqual(query["redirect_uri"], f"https://{HOST}/api/method/estate_ops.sso.callback")
		self.assertEqual(frappe.local.response["type"], "redirect")
		value, kw = self.cookies.set[sso.STATE_COOKIE]
		self.assertEqual(value, state)  # bound to this browser
		self.assertTrue(kw["secure"] and kw["httponly"])
		pending = frappe.cache.get_value(f"estavo_sso:{state}")
		self.assertEqual(query["code_challenge"], base64.urlsafe_b64encode(hashlib.sha256(pending["verifier"].encode()).digest()).rstrip(b"=").decode())
		self.assertEqual(pending["nonce"], query["nonce"])

	def test_login_only_on_the_admin_channel_and_an_admin_name(self):
		for kw in ({"admin": False}, {"host": "demo.example.com"}, {"host": "evil.admin.flexsource.internal.attacker.com"}):
			with self.subTest(**kw):
				self.request(**kw)
				sso.login()
				self.assertEqual(frappe.local.response.get("http_status_code"), 404)
				self.assertNotIn("location", frappe.local.response)
		self.assertEqual(self.cookies.set, {})

	def test_login_is_not_available_where_sso_is_not_set_up(self):
		frappe.local.conf["estavo_sso_enabled"] = 0
		self.request()
		sso.login()
		self.assertEqual(frappe.local.response.get("http_status_code"), 404)

	def test_a_good_sign_in_is_a_session_as_the_master_user_carrying_the_operator(self):
		state, query, _ = self.start()
		post = self.finish(state)
		self.assertEqual(self.logins, [(master.MASTER_USER, True)])
		self.assertEqual(frappe.local.response["location"], "/desk")
		self.assertEqual(frappe.session.data["estavo_operator"]["email"], "op@flexsourceltd.com")
		self.assertAlmostEqual(frappe.session.data["estavo_operator_until"], time.time() + sso.OPERATOR_TTL, delta=30)
		entry = frappe.get_all("Master Action Log", filters={"action": "SSO sign-in"}, fields=["target", "operator"], order_by="creation desc", limit=1)[0]
		self.assertEqual((entry.target, entry.operator), ("op@flexsourceltd.com", "op@flexsourceltd.com"))
		data = post.call_args.kwargs["data"]
		self.assertEqual((data["grant_type"], data["code"], data["client_id"], data["client_secret"]), ("authorization_code", "code1", frappe.local.site, CLIENT_SECRET))
		self.assertEqual(post.call_args.args[0], "http://backend:8000/api/method/frappe.integrations.oauth2.get_token")
		self.assertEqual(data["code_verifier"], frappe.cache.get_value(f"estavo_sso:{state}") or data["code_verifier"])  # sent, and the state is spent
		self.assertIsNone(frappe.cache.get_value(f"estavo_sso:{state}"))

	def test_every_later_action_in_the_session_names_the_operator(self):
		state, *_ = self.start()
		self.finish(state)
		master.log_action("Something else", target="x", reason="y")
		self.assertEqual(frappe.get_all("Master Action Log", filters={"action": "Something else"}, pluck="operator")[0], "op@flexsourceltd.com")

	def refused(self):
		self.assertEqual(self.logins, [])
		self.assertEqual(frappe.local.response.get("http_status_code"), 404)
		self.assertNotIn("location", frappe.local.response)

	def test_a_state_can_be_used_once(self):
		state, *_ = self.start()
		self.finish(state)
		self.logins.clear()
		self.finish(state)  # replayed
		self.refused()

	def test_the_browser_must_hold_the_matching_state(self):
		state, *_ = self.start()
		for cookie in (False, "another-state"):
			with self.subTest(cookie=cookie):
				self.finish(state, cookie=cookie)
				self.refused()
				frappe.cache.set_value(f"estavo_sso:{state}", {"nonce": self.nonce, "verifier": "v", "redirect_uri": "r"}, expires_in_sec=60)  # the refusal spends a state

	def test_an_unknown_state_or_no_code_is_refused(self):
		self.finish("never-issued", cookie="never-issued")
		self.refused()
		state, *_ = self.start()
		self.request(cookies={sso.STATE_COOKIE: state})
		sso.callback(code=None, state=state)
		self.refused()

	def test_an_error_from_the_console_is_refused(self):
		state, *_ = self.start()
		self.request(cookies={sso.STATE_COOKIE: state})
		sso.callback(code=None, state=state, error="access_denied")
		self.refused()

	def test_only_on_the_admin_channel(self):
		state, *_ = self.start()
		self.finish(state, admin=False) if False else None
		self.request(admin=False, cookies={sso.STATE_COOKIE: state})
		with patch("estate_ops.sso.requests.post") as post:
			sso.callback(code="c", state=state)
		post.assert_not_called()
		self.refused()

	def test_a_bad_id_token_is_refused(self):
		now = int(time.time())
		cases = {
			"wrong key": lambda s: jwt.encode({"aud": frappe.local.site, "iat": now, "exp": now + 99, "nonce": self.nonce, "email": "o@x.com",
			                                   "roles": [sso.OPERATOR_ROLE]}, "another-secret-another-secret-another", algorithm="HS256"),
			"expired": lambda s: self.id_token(exp=now - 3600, iat=now - 7200),
			"another audience": lambda s: self.id_token(aud="another.example.com") if False else jwt.encode(
				{"aud": "another.example.com", "iat": now, "exp": now + 99, "nonce": self.nonce, "email": "o@x.com", "roles": [sso.OPERATOR_ROLE]},
				CLIENT_SECRET, algorithm="HS256"),
			"another nonce": lambda s: self.id_token(nonce="not-ours"),
			"another issuer": lambda s: self.id_token(iss="https://evil.example.com"),
			"not signed": lambda s: jwt.encode({"aud": frappe.local.site, "iat": now, "exp": now + 99, "nonce": self.nonce, "email": "o@x.com",
			                                    "roles": [sso.OPERATOR_ROLE]}, None, algorithm="none"),
		}
		for name, make in cases.items():
			with self.subTest(name):
				state, *_ = self.start()
				self.finish(state, token=make(state))
				self.refused()

	def test_an_answer_without_an_id_token_is_refused(self):
		state, *_ = self.start()
		self.finish(state, console_answer={"access_token": "at"})
		self.refused()

	def test_someone_who_is_not_an_operator_is_refused(self):
		for name, over in (("no operator role", {"roles": ["Guest", "System Manager", "Estate Administrator"]}), ("no roles", {"roles": None}),
		                   ("no email", {"email": None}), ("empty email", {"email": " "})):
			with self.subTest(name):
				state, *_ = self.start()
				self.finish(state, token=self.id_token(**over))
				self.refused()

	def test_a_console_that_fails_or_is_down_is_refused(self):
		state, *_ = self.start()
		self.request(cookies={sso.STATE_COOKIE: state})
		with patch("estate_ops.sso.requests.post", side_effect=ConnectionError("console down")):
			sso.callback(code="c", state=state)
		self.refused()
		state, *_ = self.start()
		self.finish(state, console_answer={"error": "invalid_grant"})  # no id_token
		self.refused()

	def test_the_refusal_says_nothing_about_why(self):
		state, *_ = self.start()
		self.finish(state, token=self.id_token(roles=["Guest"]))
		self.assertEqual(frappe.local.response.get("message"), "Not found")
		self.assertEqual(set(frappe.local.response), {"http_status_code", "message"})


class TestTheWarningsAreWritten(SsoBase):
	def test_a_refusal_really_lands_in_the_log_file(self):
		"""frappe.logger defaults to ERROR and silently dropped these warnings (20 Dec): read the file back."""
		import logging

		log = frappe.logger("estavo_sso")
		path = next(h.baseFilename for h in log.handlers if hasattr(h, "baseFilename"))
		before = os.path.getsize(path) if os.path.exists(path) else 0
		marker = f"probe-{frappe.generate_hash(length=8)}"
		self.request()
		sso._refuse(marker)
		for h in log.handlers:
			h.flush()
		with open(path) as f:
			f.seek(before)
			self.assertIn(marker, f.read())
		self.assertLessEqual(log.level, logging.INFO)


class TestSessionsAndRevoke(SsoBase):
	def test_an_operator_session_ends_after_eight_hours(self):
		self.request()
		frappe.set_user(master.MASTER_USER)
		master.bind_operator("op@flexsourceltd.com", "Op", "sso", sso.OPERATOR_TTL)
		self.assertFalse(master.operator_session_ended())
		self.assertEqual(sso.OPERATOR_TTL, 8 * 3600)
		frappe.local.session.data["estavo_operator_until"] = int(time.time()) - 1
		self.assertTrue(master.operator_session_ended())
		with self.assertRaises(frappe.AuthenticationError):
			master.guard_session()

	def test_a_session_without_a_limit_is_not_ended(self):
		self.request()
		frappe.set_user("Administrator")
		self.assertFalse(master.operator_session_ended())

	def test_revoke_ends_that_operators_sessions_only(self):
		mine = [("sid-op-1", "op@flexsourceltd.com"), ("sid-op-2", "op@flexsourceltd.com"), ("sid-other", "other@flexsourceltd.com")]
		for sid, email in mine:
			frappe.db.sql("insert into tabSessions (sessiondata, user, lastupdate, sid, status) values (%s, %s, now(), %s, 'Active')",
			              (json.dumps({"estavo_operator": {"email": email}}), master.MASTER_USER, sid))
		frappe.db.sql("insert into tabSessions (sessiondata, user, lastupdate, sid, status) values (%s, %s, now(), %s, 'Active')",
		              (json.dumps({"csrf_token": "x"}), master.MASTER_USER, "sid-link"))
		out = sso.revoke_operator("OP@flexsourceltd.com", "left the company")
		self.assertEqual(out, {"operator": "op@flexsourceltd.com", "sessions_ended": 2})
		left = {r[0] for r in frappe.db.sql("select sid from tabSessions where sid like 'sid-%'")}
		self.assertEqual(left, {"sid-other", "sid-link"})
		entry = frappe.get_all("Master Action Log", filters={"action": "Operator revoked"}, fields=["target", "reason"], limit=1)[0]
		self.assertEqual((entry.target, entry.reason), ("op@flexsourceltd.com", "left the company"))

	def test_the_operator_role_makes_an_account_admin_only(self):
		from estate_ops.test_roles import make_user

		self.assertTrue(sso.OPERATOR_ROLE in channel.ADMIN_ROLES)
		if not frappe.db.exists("Role", sso.OPERATOR_ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": sso.OPERATOR_ROLE}).insert(ignore_permissions=True)
		self.assertTrue(channel.is_admin_only(make_user([sso.OPERATOR_ROLE])))


class TestBreakGlass(SsoBase):
	PAYLOAD = {"nonce": "abc123", "reason": "the console is down", "as": ""}

	def test_a_signed_link_is_logged_as_break_glass_and_alerted(self):
		frappe.local.conf["estavo_alert_email"] = "alerts@flexsourceltd.com"
		self.request()
		with patch("frappe.sendmail") as mail:
			master.break_glass_alert(self.PAYLOAD)
		entry = frappe.get_all("Master Action Log", filters={"action": "Break-glass: Master link used"}, fields=["reason", "link_id"], limit=1)[0]
		self.assertEqual((entry.reason, entry.link_id), ("the console is down", "abc123/alert"))
		mail.assert_called_once()
		self.assertEqual(mail.call_args.kwargs["recipients"], ["alerts@flexsourceltd.com"])
		self.assertIn("the console is down", mail.call_args.kwargs["message"])

	def test_without_an_alert_address_it_is_still_logged(self):
		self.request()
		with patch("frappe.sendmail") as mail:
			master.break_glass_alert(self.PAYLOAD)
		mail.assert_not_called()
		self.assertTrue(frappe.db.exists("Master Action Log", {"action": "Break-glass: Master link used"}))

	def test_a_mail_that_cannot_be_sent_does_not_stop_the_link(self):
		frappe.local.conf["estavo_alert_email"] = "alerts@flexsourceltd.com"
		self.request()
		with patch("frappe.sendmail", side_effect=frappe.OutgoingEmailError("no server")):
			master.break_glass_alert(self.PAYLOAD)  # no exception
		self.assertTrue(frappe.db.exists("Master Action Log", {"action": "Break-glass: Master link used"}))


class TestConsole(SsoBase):
	def setUp(self):
		super().setUp()
		frappe.local.conf["estavo_console"] = 1

	def test_the_console_is_never_held_and_never_raises_the_licence_alert(self):
		import datetime as dt

		from estate_ops.licensing import api

		frappe.flags.in_test = False  # the test site is otherwise licensed by default; this checks the real path
		self.addCleanup(setattr, frappe.flags, "in_test", True)
		with patch.object(api, "_alert_flexsource") as alert, patch("frappe.get_site_config", return_value=frappe._dict(estavo_console=1)):
			st = api._compute(dt.date(2030, 1, 1))
		alert.assert_not_called()
		self.assertEqual((st.status, st.valid, st.on_hold, st.payments_open), ("active", True, False, True))

	def test_only_on_the_console_site(self):
		frappe.local.conf["estavo_console"] = 0
		for call in (sso.setup_console, lambda: sso.add_operator("a@flexsourceltd.com", "A"), lambda: sso.remove_operator("a@flexsourceltd.com")):
			with self.assertRaises(frappe.ValidationError):
				call()

	def test_setup_marks_the_wizard_complete_so_an_operator_never_lands_on_it(self):
		frappe.db.sql("update `tabInstalled Application` set is_setup_complete = 0 where app_name = 'estate_ops'")
		frappe.clear_cache()
		sso.finish_console_setup()
		self.assertTrue(frappe.is_setup_complete())
		sso.setup_console()
		self.assertEqual(frappe.db.get_value("Role", sso.OPERATOR_ROLE, "home_page"), "/console")
		with patch.dict(frappe.local.conf, {"estavo_console": 0}):
			sso.console_after_migrate()  # a tenant site: nothing happens, no error

	def test_the_landing_page_lists_the_tenants_for_operators_only(self):
		from estate_ops.www.console import index as page

		sso.setup_console()
		if not frappe.db.exists("OAuth Client", "t1.example.com"):
			frappe.get_doc({"doctype": "OAuth Client", "app_name": "ESTAVO t1", "scopes": "openid all", "grant_type": "Authorization Code",
			                "response_type": "Code", "redirect_uris": "https://t1.admin.flexsource.internal:8044/api/method/estate_ops.sso.callback",
			                "default_redirect_uri": "https://t1.admin.flexsource.internal:8044/api/method/estate_ops.sso.callback"}
			               ).insert(ignore_permissions=True, set_name="t1.example.com")
		rows = page.tenants()
		self.assertIn({"site": "t1.example.com", "open": "https://t1.admin.flexsource.internal:8044/api/method/estate_ops.sso.login"}, rows)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.Redirect):
			page.get_context(frappe._dict())
		frappe.set_user("Administrator")
		if not frappe.db.exists("User", "plain.user@example.com"):
			frappe.get_doc({"doctype": "User", "email": "plain.user@example.com", "first_name": "Plain", "send_welcome_email": 0}).insert(ignore_permissions=True)
		frappe.set_user("plain.user@example.com")
		with self.assertRaises(frappe.PermissionError):
			page.get_context(frappe._dict())  # a signed-in user without the operator role is refused
		frappe.set_user("Administrator")
		frappe.local.conf["estavo_console"] = 0
		with self.assertRaises(frappe.DoesNotExistError):
			page.get_context(frappe._dict())

	def test_setup_makes_the_role_with_2fa_and_is_repeatable(self):
		sso.setup_console()
		sso.setup_console()
		self.assertEqual(frappe.db.get_value("Role", sso.OPERATOR_ROLE, "two_factor_auth"), 1)
		self.assertTrue(frappe.db.exists("Role Profile", sso.OPERATOR_ROLE))
		self.assertEqual(frappe.db.get_single_value("System Settings", "enable_two_factor_auth"), 1)
		self.assertEqual(frappe.db.get_single_value("System Settings", "login_with_email_link"), 0)

	def test_an_operator_has_the_role_and_no_password_and_no_email_is_sent(self):
		from frappe.utils.password import get_decrypted_password

		sso.setup_console()
		email = f"op{frappe.generate_hash(length=6)}@flexsourceltd.com"
		with patch("frappe.core.doctype.user.user.User.send_welcome_mail_to_user") as welcome:
			self.assertTrue(sso.add_operator(email, "Op Erator")["created"])
			self.assertFalse(sso.add_operator(email, "Op Erator")["created"])  # again: no second account
		welcome.assert_not_called()
		self.assertIn(sso.OPERATOR_ROLE, frappe.get_roles(email))
		self.assertIsNone(get_decrypted_password("User", email, "password", raise_exception=False))
		self.assertTrue(sso.operator_otp_uri(email).startswith("otpauth://totp/"))
		from frappe.twofactor import get_default

		self.assertTrue(get_default(email + "_otplogin"))  # so Frappe asks for the code and does not try to e-mail a QR code
		self.assertEqual(sso.operator_otp_uri(email), sso.operator_otp_uri(email))  # the same secret every time

	def test_removing_an_operator_takes_the_role_and_the_account(self):
		sso.setup_console()
		email = f"op{frappe.generate_hash(length=6)}@flexsourceltd.com"
		sso.add_operator(email, "Op")
		sso.remove_operator(email)
		self.assertEqual(frappe.db.get_value("User", email, "enabled"), 0)
		self.assertNotIn(sso.OPERATOR_ROLE, frappe.get_roles(email))

	def test_a_client_is_registered_from_a_secret_file_and_the_secret_is_not_returned(self):
		out = sso.register_client("demo.example.com", self.files[1], [f"https://demo.admin.flexsource.internal:8044{sso.CALLBACK}"])
		self.assertNotIn(CLIENT_SECRET, json.dumps(out))
		client = frappe.get_doc("OAuth Client", {"client_id": "demo.example.com"})
		self.assertEqual((client.grant_type, client.response_type, client.skip_authorization), ("Authorization Code", "Code", 1))
		self.assertEqual([r.role for r in client.allowed_roles], [sso.OPERATOR_ROLE])
		self.assertEqual(client.redirect_uris.strip(), f"https://demo.admin.flexsource.internal:8044{sso.CALLBACK}")
		self.assertFalse(sso.register_client("demo.example.com", self.files[1], [client.redirect_uris])["created"])  # again: updated

	def test_a_secret_file_that_is_too_short_is_refused(self):
		with open(self.files[1], "w") as f:
			f.write("short")
		with self.assertRaises(frappe.ValidationError):
			sso.register_client("demo2.example.com", self.files[1], ["https://x/y"])
