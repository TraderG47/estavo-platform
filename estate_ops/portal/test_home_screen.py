"""Home-screen icons (browser addendum §4; Q-16 is checked on real phones)."""

import json
import pathlib
import struct

import frappe
from frappe.tests import IntegrationTestCase

APP = pathlib.Path(__file__).resolve().parents[1]
BASE = "/assets/estate_ops/estate_ops/"


def served(url: str) -> pathlib.Path:
	assert url.startswith(BASE), url
	return APP / "public" / "estate_ops" / url[len(BASE):]


class TestHomeScreen(IntegrationTestCase):
	def test_the_two_manifests_and_their_icons_exist_where_they_are_linked(self):
		for file, name, start in (("manifest.json", "ESTAVO", "/my-estate"), ("manifest-gate.json", "ESTAVO Gate", "/gate")):
			data = json.loads(served(BASE + file).read_text())
			self.assertEqual((data["name"], data["start_url"], data["scope"], data["display"]), (name, start, start, "standalone"))
			self.assertEqual([(i["sizes"], i["purpose"]) for i in data["icons"]], [("192x192", "any"), ("512x512", "any"), ("192x192", "maskable"), ("512x512", "maskable")])
			for icon in data["icons"]:
				raw = served(icon["src"]).read_bytes()
				self.assertEqual("%dx%d" % struct.unpack(">II", raw[16:24]), icon["sizes"])
		for file, size in (("apple-touch-icon-180.png", 180), ("favicon-32.png", 32), ("favicon-16.png", 16)):
			self.assertEqual(struct.unpack(">II", served(BASE + file).read_bytes()[16:24]), (size, size))
		self.assertTrue(served(BASE + "favicon.ico").read_bytes().startswith(b"\x00\x00\x01\x00"))

	def test_the_service_worker_still_caches_nothing(self):
		source = served(BASE + "service-worker.js").read_text()
		for word in ("caches", "respondWith", "push"):
			self.assertNotIn(word, source)

	def test_the_pages_link_them_in_the_head(self):
		# the manifest is per site (the estate's own name and colour): a route, not a shared static file (phase 4)
		for template, app in (("templates/estate_page.html", "portal"), ("www/gate/index.html", "gate")):
			source = (APP / template).read_text()
			self.assertIn("{% block head_include %}", source)
			self.assertIn(f'manifest_app="{app}"', source)
		html = frappe.render_template("templates/includes/estate_app_head.html", {"manifest_app": "portal", "estavo_brand": {"estate_name": "ESTAVO"}})
		for text in ('href="/api/method/estate_ops.branding.manifest?app=portal"', f'href="{BASE}apple-touch-icon-180.png"',
		             'name="apple-mobile-web-app-title" content="ESTAVO"'):
			self.assertIn(text, html)

	def test_a_resident_page_really_renders_the_tags(self):
		"""The include was guarded by frappe.local, which a page template cannot see, so it never appeared (14 Dec 2026)."""
		from frappe.utils import set_request
		from frappe.website.serve import get_response_content

		request = getattr(frappe.local, "request", None)
		frappe.set_user("Guest")
		try:
			set_request(method="GET", path="/my-estate/paylink")
			html = get_response_content("my-estate/paylink")
		finally:
			frappe.local.request = request
			frappe.set_user("Administrator")
		self.assertIn('<link rel="manifest" href="/api/method/estate_ops.branding.manifest?app=portal">', html)  # per site (phase 4)
		self.assertIn(f'href="{BASE}apple-touch-icon-180.png"', html)

	def test_the_tab_icon_is_ours_unless_one_is_chosen_in_website_settings(self):
		from estate_ops.portal import brand

		context = frappe._dict(favicon="/assets/erpnext/images/erpnext-favicon.svg")
		brand.website_icons(context)
		self.assertEqual(context.favicon, BASE + "favicon.ico")
		self.assertIn("favicon-16.png", context.head_html)
		chosen = frappe._dict(favicon="/files/own.png")
		brand.website_icons(chosen)
		self.assertEqual((chosen.favicon, chosen.get("head_html")), ("/files/own.png", None))

	def test_the_sign_in_page_carries_it(self):
		from frappe.utils import set_request
		from frappe.website.serve import get_response_content

		request = getattr(frappe.local, "request", None)
		frappe.set_user("Guest")
		try:
			set_request(method="GET", path="/login")
			html = get_response_content("login")
		finally:
			frappe.local.request = request
			frappe.set_user("Administrator")
		self.assertIn(BASE + "favicon.ico", html)
		self.assertIn(BASE + "favicon-32.png", html)

	def test_the_desk_carries_it_too(self):
		from frappe.utils import set_request
		from frappe.website.serve import get_response_content

		request = getattr(frappe.local, "request", None)
		try:
			set_request(method="GET", path="/desk")
			html = get_response_content("desk")
		finally:
			frappe.local.request = request
		self.assertIn(f'href="{BASE}favicon.ico" type="image/x-icon"', " ".join(html.split()))

