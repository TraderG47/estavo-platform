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
			for icon in data["icons"]:
				raw = served(icon["src"]).read_bytes()
				self.assertEqual("%dx%d" % struct.unpack(">II", raw[16:24]), icon["sizes"])
		for prefix in ("estavo", "estavo-gate"):
			self.assertEqual(struct.unpack(">II", served(f"{BASE}{prefix}-apple.png").read_bytes()[16:24]), (180, 180))

	def test_the_service_worker_still_caches_nothing(self):
		source = served(BASE + "service-worker.js").read_text()
		for word in ("caches", "respondWith", "push"):
			self.assertNotIn(word, source)

	def test_the_pages_link_them_in_the_head(self):
		for template, manifest, title in (("templates/estate_page.html", "manifest.json", "ESTAVO"), ("www/gate/index.html", "manifest-gate.json", "ESTAVO Gate")):
			source = (APP / template).read_text()
			self.assertIn("{% block head_include %}", source)
			self.assertIn(f'app_name="{title}", manifest="{manifest}"', source)
		html = frappe.render_template("templates/includes/estate_app_head.html", {"app_name": "ESTAVO", "manifest": "manifest.json", "icon": "estavo"})
		for text in (f'href="{BASE}manifest.json"', f'href="{BASE}estavo-apple.png"', 'name="apple-mobile-web-app-title" content="ESTAVO"'):
			self.assertIn(text, html)
