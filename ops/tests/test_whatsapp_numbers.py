"""ops/tenant.py whatsapp-assign / -release / -transfer: one tenant per number, platform-wide (spec 5)."""
import pathlib
import sys
import tempfile
import textwrap
import unittest

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import registry  # noqa: E402
import tenant  # noqa: E402

FILES = {
	"demo": """
		# Staging demo (comment kept)
		id: demo
		display_name: Demo Estate
		short_code: DEM
		tenant_type: estate
		bench: billing-main
		site_name: demo.example.com
		status: active
		staging: true
		whatsapp:
		  phone_number_id: "1365884419946797"
		  phone_number: "+2347070000939"
		  waba: flexsource
		  staging_real_number: true
		  note: "moves to the first customer"
		""",
	"kings": """
		id: kings
		display_name: Kings Estate
		short_code: KIN
		tenant_type: estate
		bench: other-host
		site_name: kings.example.com
		status: active
		""",
	"lakes": """
		id: lakes
		display_name: Lakes Estate
		short_code: LAK
		tenant_type: estate
		bench: billing-main
		site_name: lakes.example.com
		status: active
		""",
}


class Exit(Exception):
	pass


class WhatsAppNumbers(unittest.TestCase):
	def setUp(self):
		self.d = pathlib.Path(tempfile.mkdtemp())
		(self.d / "tenants").mkdir()
		for stem, text in FILES.items():
			(self.d / "tenants" / f"{stem}.yaml").write_text(textwrap.dedent(text).lstrip())
		(self.d / "platform.yaml").write_text("reserved_domains: [hooks.example.com]\n")
		self.kw = {"tenants_dir": self.d / "tenants", "platform_path": self.d / "platform.yaml", "committed": {}}

		def die(msg, code=1):
			raise Exit(msg)
		self._die, tenant.die = tenant.die, die

	def tearDown(self):
		tenant.die = self._die

	def load(self):
		return registry.load(self.d / "tenants", self.d / "platform.yaml", committed={})

	def refused(self, fn, *a, **kw) -> str:
		snapshot = {p: p.read_text() for p in self.d.rglob("*.yaml")}
		with self.assertRaises(Exit) as cm:
			fn(*a, **kw, **self.kw)
		self.assertEqual(snapshot, {p: p.read_text() for p in self.d.rglob("*.yaml")}, "a refusal changes nothing")
		return str(cm.exception)

	def owners(self, number):
		return [tid for tid, t in self.load().items() if registry.normalise_number(t["whatsapp"].get("phone_number")) == number]

	def test_a_duplicate_id_is_refused(self):
		out = self.refused(tenant.wa_assign, "kings", "1365884419946797", "+2348011112222", "flexsource", "gabriel", "test")
		self.assertIn("belongs to demo", out)

	def test_a_duplicate_number_with_another_id_is_refused_on_any_host(self):
		out = self.refused(tenant.wa_assign, "kings", "5550001112", "+234 707-000-0939", "estate", "gabriel", "test", waba_id="7770001112")
		self.assertIn("belongs to demo", out)  # kings is on another host, the number written differently

	def test_assign_writes_the_number_and_the_log(self):
		tenant.wa_assign("kings", "5550001112", "+2348011112222", "estate", "gabriel", "onboarding", waba_id="7770001112", **self.kw)
		t = self.load()["kings"]
		self.assertEqual(t["whatsapp"]["phone_number"], "+2348011112222")
		self.assertEqual([(e["event"], e["by"], e["reason"]) for e in t["whatsapp_log"]], [("assigned", "gabriel", "onboarding")])

	def test_transfer_leaves_exactly_one_owner_and_logs_both_sides(self):
		out = tenant.wa_transfer("demo", "lakes", "gabriel", "first customer", **self.kw)
		self.assertEqual(out["to"], "lakes")
		tenants = self.load()
		self.assertEqual(self.owners("+2347070000939"), ["lakes"])
		self.assertEqual(tenants["lakes"]["whatsapp"]["phone_number_id"], "1365884419946797")
		self.assertNotIn("staging_real_number", tenants["lakes"]["whatsapp"])  # a customer tenant: a plain real number
		self.assertEqual(tenants["demo"]["whatsapp"], {})
		self.assertEqual([(e["event"], e["other_tenant"], e["by"], e["reason"]) for e in tenants["demo"]["whatsapp_log"]],
		                 [("transferred_out", "lakes", "gabriel", "first customer")])
		self.assertEqual([(e["event"], e["other_tenant"]) for e in tenants["lakes"]["whatsapp_log"]], [("transferred_in", "demo")])
		self.assertIn("# Staging demo (comment kept)", (self.d / "tenants/demo.yaml").read_text())
		# and the committed registry accepts the move (it was made by the command, not by hand)
		committed = {"demo": yaml.safe_load(textwrap.dedent(FILES["demo"]))}
		registry.load(self.d / "tenants", self.d / "platform.yaml", committed=committed)

	def test_transfer_to_a_tenant_that_has_a_number_is_refused(self):
		tenant.wa_assign("lakes", "5550001112", "+2348011112222", "flexsource", "gabriel", "x", **self.kw)
		self.assertIn("already has a WhatsApp number", self.refused(tenant.wa_transfer, "demo", "lakes", "gabriel", "x"))

	def test_a_released_number_needs_confirm_to_be_reused(self):
		tenant.wa_release("demo", "gabriel", "demo ends", **self.kw)
		self.assertEqual(self.owners("+2347070000939"), [])
		released = registry.released_numbers(registry.load_platform(self.d / "platform.yaml"))
		self.assertEqual([(e["tenant"], e["phone_number"], e["reason"]) for e in released], [("demo", "+2347070000939", "demo ends")])
		out = self.refused(tenant.wa_assign, "lakes", "1365884419946797", "+2347070000939", "flexsource", "gabriel", "reuse")
		self.assertIn("--confirm", out)
		out = tenant.wa_assign("lakes", "1365884419946797", "+2347070000939", "flexsource", "gabriel", "reuse", confirm=True, **self.kw)
		self.assertTrue(out["reused"])
		self.assertEqual(self.owners("+2347070000939"), ["lakes"])
		self.assertTrue(self.load()["lakes"]["whatsapp_log"][-1]["reuse_confirmed"])

	def test_a_released_number_put_back_by_hand_is_refused(self):
		tenant.wa_release("demo", "gabriel", "demo ends", **self.kw)
		path = self.d / "tenants/lakes.yaml"
		path.write_text(path.read_text() + 'whatsapp: {phone_number_id: "1365884419946797", phone_number: "+2347070000939", waba: flexsource}\n')
		with self.assertRaises(registry.RegistryError) as cm:
			self.load()
		self.assertIn("reusing it needs ops/tenant.py whatsapp-assign ... --confirm", "\n".join(cm.exception.problems))


if __name__ == "__main__":
	unittest.main()
