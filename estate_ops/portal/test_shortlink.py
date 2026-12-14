"""/l/<token>: the short form of the LOGIN link."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from estate_ops.portal import shortlink
from estate_ops.utils.redact import redact

LONG = "https://portal.example/api/method/frappe.www.login.login_via_key?key=0f1e2d3c4b5a69788796a5b4c3d2e1f0"


class TestShortLink(IntegrationTestCase):
	def context(self, token):
		page = frappe.get_attr("estate_ops.www.my-estate.loginlink.get_context")
		frappe.local.form_dict = frappe._dict(token=token)
		frappe.local.flags.redirect_location = None
		return page(frappe._dict())

	def test_it_redirects_to_the_login_link_and_is_short(self):
		short = shortlink.shorten(LONG, 10)
		token = short.rsplit("/", 1)[1]
		self.assertIn("/l/", short)
		self.assertLess(len(short.split("/l/")[1]), 30)
		with self.assertRaises(frappe.Redirect) as stop:
			self.context(token)
		self.assertEqual((stop.exception.http_status_code, frappe.local.flags.redirect_location), (302, LONG))

	def test_an_unknown_or_expired_token_says_so(self):
		with patch("estate_ops.portal.link_log.record") as record:
			self.context("nothing-here-at-all")
		record.assert_called_once()
		self.assertEqual(frappe.local.response["http_status_code"], 410)

	def test_logs_keep_only_the_tail_of_the_token(self):
		short = shortlink.shorten(LONG, 10)
		self.assertNotIn(short.rsplit("/", 1)[1], redact(f"Tap to log in: {short}"))
