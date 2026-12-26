"""Tests for ops/registry.py. Run: python3 -m unittest discover -s ops/tests  (no Frappe needed)."""
import pathlib
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import registry  # noqa: E402

GOOD = {
	"alpha": """
		id: alpha
		display_name: Alpha Estate
		short_code: ALP
		tenant_type: estate
		bench: billing-main
		site_name: alpha.example.com
		extra_domains: [www.alpha.example.com]
		status: active
		whatsapp: {phone_number_id: "1234567890", phone_number: "+2341234567890", waba_id: "9876543210", waba: flexsource}
		payments: {provider: paystack}
		""",
	"beta": """
		id: beta
		display_name: Beta Rentals
		short_code: BET
		tenant_type: rental
		bench: billing-main
		site_name: beta.example.com
		status: suspended
		""",
	"gamma": """
		id: gamma
		display_name: Gamma
		short_code: GAM
		tenant_type: estate
		bench: other-host
		site_name: gamma.example.com
		status: active
		""",
}


class RegistryTest(unittest.TestCase):
	def registry(self, files: dict, platform: str = "reserved_domains: [hooks.example.com]"):
		d = pathlib.Path(tempfile.mkdtemp())
		(d / "tenants").mkdir()
		for stem, text in files.items():
			(d / "tenants" / f"{stem}.yaml").write_text(textwrap.dedent(text))
		(d / "platform.yaml").write_text(platform)
		return registry.load(d / "tenants", d / "platform.yaml", committed=self.committed)

	committed = {}

	def problems(self, files: dict, **kw) -> str:
		with self.assertRaises(registry.RegistryError) as cm:
			self.registry(files, **kw)
		return "\n".join(cm.exception.problems)

	def change(self, stem: str, old: str, new: str) -> dict:
		files = {k: textwrap.dedent(v) for k, v in GOOD.items()}
		assert old in files[stem], old
		files[stem] = files[stem].replace(old, new)
		return files

	def test_valid_registry_and_defaults(self):
		t = self.registry(GOOD)
		self.assertEqual(sorted(t), ["alpha", "beta", "gamma"])
		self.assertEqual(t["beta"]["company"], {"name": "Beta Rentals", "country": "Nigeria", "currency": "NGN", "time_zone": "Africa/Lagos"})
		self.assertEqual(t["beta"]["backup"]["r2_prefix"], "beta")
		self.assertEqual(t["beta"]["extra_domains"], [])

	def test_short_code_must_be_unique(self):
		self.assertIn("short code 'ALP' is used by both alpha and beta", self.problems(self.change("beta", "short_code: BET", "short_code: ALP")))

	def test_site_name_must_be_unique(self):
		self.assertIn("domain 'alpha.example.com' is used by both alpha and beta",
			self.problems(self.change("beta", "site_name: beta.example.com", "site_name: alpha.example.com")))

	def test_extra_domain_cannot_be_another_tenants_site(self):
		files = self.change("beta", "status: suspended", "status: suspended\nextra_domains: [www.alpha.example.com]")
		self.assertIn("domain 'www.alpha.example.com' is used by both alpha and beta", self.problems(files))

	def test_domains_compare_case_insensitively(self):
		files = self.change("beta", "site_name: beta.example.com", "site_name: beta.example.com\nextra_domains: [ALPHA.example.com]")
		self.assertIn("lowercase domain", self.problems(files))

	def test_reserved_platform_domain_refused(self):
		self.assertIn("reserved for the platform", self.problems(self.change("beta", "site_name: beta.example.com", "site_name: hooks.example.com")))

	def test_unique_across_benches(self):
		self.assertIn("short code 'ALP'", self.problems(self.change("gamma", "short_code: GAM", "short_code: ALP")))

	def test_whatsapp_rules(self):
		wa = lambda text: self.change("beta", "status: suspended", "status: suspended\n" + text)  # noqa: E731
		cases = [
			('whatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112"}', "needs its waba (flexsource or estate)"),
			('whatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba: estate}', "estate-owned WABA needs its waba_id"),
			('staging: true\nwhatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba: flexsource, staging_real_number: true}', "needs a note"),
			('whatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba: flexsource, staging_real_number: true, note: x}', "never has test_number or staging_real_number"),
			('staging: true\nwhatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba: flexsource, test_number: true, staging_real_number: true, note: x}', "exclude each other"),
			('whatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba_id: "7770001112", waba: shared}', "waba must be one of flexsource, estate"),
			('whatsapp: {waba_id: "7770001112", waba: estate}', "go with a phone_number_id"),
			('whatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba_id: "7770001112", waba: estate, test_number: true}', "never has test_number or staging_real_number"),
			('staging: true\nwhatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba_id: "7770001112", waba: estate}', "uses Meta's test number (test_number: true)"),
			('whatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba_id: "9876543210", waba: estate}', "Flexsource's WABA, so waba must be flexsource"),
			('whatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba_id: "1111222233", waba: flexsource}', "Flexsource's WABA name different waba_ids"),
		]
		for text, msg in cases:
			with self.subTest(text=text):
				self.assertIn(msg, self.problems(wa(text)))
		# accepted: an estate on its own WABA, a second estate on Flexsource's, a staging tenant on the test number, no number
		for text in ('whatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba_id: "7770001112", waba: estate}',
		             'whatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba_id: "9876543210", waba: flexsource}',
		             'staging: true\nwhatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba_id: "9876543210", waba: flexsource, test_number: true}',
		             'staging: true\nwhatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba: flexsource, staging_real_number: true, note: "moves on"}',
		             "whatsapp: {}"):
			with self.subTest(text=text):
				self.registry(wa(text))

	def test_estate_waba_is_not_shared(self):
		files = dict(GOOD)
		files["alpha"] = GOOD["alpha"].replace("waba: flexsource", "waba: estate")
		files["beta"] = GOOD["beta"].replace("status: suspended", 'status: suspended\n\t\twhatsapp: {phone_number_id: "5550001112", phone_number: "+2345550001112", waba_id: "9876543210", waba: estate}')
		self.assertIn("WhatsApp estate WABA '9876543210' is used by both alpha and beta", self.problems(files))

	def test_whatsapp_number_and_backup_prefix_unique(self):
		files = self.change("beta", "status: suspended", 'status: suspended\nwhatsapp: {phone_number_id: "1234567890", phone_number: "+2341234567890"}\nbackup: {r2_prefix: alpha}')
		out = self.problems(files)
		self.assertIn("WhatsApp phone_number_id '1234567890' is used by both alpha and beta", out)
		self.assertIn("R2 backup prefix 'alpha' is used by both alpha and beta", out)

	def test_whatsapp_phone_number_unique_whatever_the_id(self):
		files = self.change("beta", "status: suspended", 'status: suspended\nwhatsapp: {phone_number_id: "5550001112", phone_number: "+2341234567890", waba: flexsource}')
		self.assertIn("WhatsApp number '+2341234567890' is used by both alpha and beta", self.problems(files))

	def test_whatsapp_phone_number_required_and_e164(self):
		for number, msg in ((None, "needs its phone_number in E.164"), ('"+234 707 000 0939"', "must be E.164"), ('"07070000939"', "must be E.164")):
			extra = f", phone_number: {number}" if number else ""
			files = self.change("beta", "status: suspended", f'status: suspended\nwhatsapp: {{phone_number_id: "5550001112"{extra}, waba: flexsource}}')
			with self.subTest(number=number):
				self.assertIn(msg, self.problems(files))

	def test_a_number_moved_by_hand_is_refused(self):
		committed = {"alpha": {"whatsapp": {"phone_number_id": "1234567890", "phone_number": "+2341234567890"}}}
		files = self.change("alpha", 'whatsapp: {phone_number_id: "1234567890", phone_number: "+2341234567890", waba_id: "9876543210", waba: flexsource}', "whatsapp: {}")
		with self.assertRaises(registry.RegistryError) as cm:
			d = pathlib.Path(tempfile.mkdtemp())
			(d / "tenants").mkdir()
			for stem, text in files.items():
				(d / "tenants" / f"{stem}.yaml").write_text(textwrap.dedent(text))
			(d / "platform.yaml").write_text("")
			registry.load(d / "tenants", d / "platform.yaml", committed=committed)
		self.assertIn("changed by hand; use ops/tenant.py whatsapp-release or whatsapp-transfer", "\n".join(cm.exception.problems))

	def test_sections_keep_the_rest_of_the_file(self):
		text = "id: x\nlicences:   # log\n  - serial: 1\nwhatsapp: {}\nbackup:\n  r2_prefix: x\n"
		out = registry.set_section(text, "whatsapp", 'whatsapp:\n  phone_number_id: "1"\n')
		self.assertEqual(out, 'id: x\nlicences:   # log\n  - serial: 1\nwhatsapp:\n  phone_number_id: "1"\nbackup:\n  r2_prefix: x\n')
		out = registry.append_to_list_section(out, "licences", "licences:", "  - serial: 2\n")
		self.assertIn("  - serial: 1\n  - serial: 2\nwhatsapp:", out)
		self.assertTrue(registry.append_to_list_section(out, "whatsapp_log", "whatsapp_log:", "  - at: x\n").endswith("whatsapp_log:\n  - at: x\n"))

	def test_unknown_keys_and_secrets_refused(self):
		out = self.problems(self.change("alpha", "status: active", "status: active\nwhatsapp_token: abc"))
		self.assertIn("unknown key 'whatsapp_token'", out)
		out = self.problems(self.change("alpha", 'waba_id: "9876543210"', 'waba_id: "9876543210", access_token: x'))
		self.assertIn("unknown key 'whatsapp.access_token'", out)
		out = self.problems(self.change("alpha", "display_name: Alpha Estate", "display_name: EAAGm0PX4ZCpsBAKZCZBb1234567890abcdefghij"))
		self.assertIn("looks like a credential", out)

	def test_field_rules(self):
		cases = [
			("id: alpha", "id: Alpha", "must match the file name"),
			("short_code: ALP", "short_code: alp", "3-4 capital letters"),
			("short_code: ALP", "short_code: AL", "3-4 capital letters"),
			("short_code: ALP", "short_code: ALPHA", "3-4 capital letters"),
			("short_code: ALP", "short_code: AL1", "3-4 capital letters"),
			("short_code: ALP", "short_code: AXE", "must relate to the company 'Alpha Estate'"),
			("short_code: ALP", "short_code: BAE", "must relate to the company"),
			("tenant_type: estate", "tenant_type: hotel", "tenant_type must be one of"),
			("status: active", "status: deleted", "status must be one of"),
			("site_name: alpha.example.com", "site_name: http://alpha.example.com", "must be a lowercase domain"),
			('phone_number_id: "1234567890", phone_number: "+2341234567890"', "phone_number_id: 1234567890", "must be quoted"),
			("provider: paystack", "provider: stripe", "payments.provider must be one of"),
			("provider: paystack", "provider: squad", "payments.provider must be one of"),
			("provider: paystack", "provider: paystack, environment: sandbox", "payments.environment must be test or live"),
			("provider: paystack", "provider: paystack, environment: live", "set only by ops/tenant.py paystack-environment"),
			("provider: paystack", "provider: paystack, environment: live, environment_log: [{to: test, requested_by: x}]",
			 "set only by ops/tenant.py paystack-environment"),
			("provider: paystack", "provider: paystack, environment: live, allow_no_subaccount: true", "cannot be combined with allow_no_subaccount"),
			("provider: paystack", "provider: paystack, allow_no_subaccount: yes please", "allow_no_subaccount must be true or false"),
			("provider: paystack", "provider: paystack, allow_no_subaccount: true", "for staging tenants only"),
			("bench: billing-main\n", "", "missing bench"),
		]
		for old, new, expected in cases:
			with self.subTest(new=new):
				self.assertIn(expected, self.problems(self.change("alpha", old, new)))

	def test_a_logged_switch_to_live_is_valid(self):
		new = ("provider: paystack, environment: live, environment_log: "
		       "[{at: '2026-12-19T00:00:00+00:00', from: test, to: live, by: gabriel, requested_by: Gabriel}]")
		tenants = self.registry(self.change("alpha", "provider: paystack", new))  # loads without a problem
		self.assertEqual(tenants["alpha"]["payments"]["environment"], "live")

	def test_prefix_relates_to_company(self):
		self.assertTrue(registry.related("LCT", "Lagoon Court"))
		self.assertTrue(registry.related("DEM", "Demo Estate"))
		self.assertTrue(registry.related("RNT", "Rent Portal"))
		self.assertTrue(registry.related("ALES", "Alpha Estate"))
		self.assertFalse(registry.related("LTC", "Lagoon Court"))  # letters out of order
		self.assertFalse(registry.related("CLT", "Lagoon Court"))  # wrong first letter
		# company.name, when given, is what the prefix relates to
		files = self.change("alpha", "status: active\n", "status: active\ncompany: {name: Lagoon Court}\n")
		self.assertIn("must relate to the company 'Lagoon Court'", self.problems(files))

	def test_locked_prefix_is_permanent(self):
		locked = {k: dict(v, prefix_locked=True) for k, v in self.registry(GOOD).items() if k == "alpha"}
		self.committed = locked
		try:
			changed = self.change("alpha", "short_code: ALP", "short_code: ALE\nprefix_locked: true")
			self.assertIn("prefix ALP- is locked", self.problems(changed))
			self.assertIn("prefix_locked cannot be removed", self.problems(self.change("alpha", "short_code: ALP", "short_code: ALP")))
			gone = {k: v for k, v in GOOD.items() if k != "alpha"}
			self.assertIn("cannot leave the registry", self.problems(gone))
			kept = self.change("alpha", "status: active\n", "status: active\nprefix_locked: true\n")
			self.assertIn("alpha", self.registry(kept))
		finally:
			self.committed = {}

	def test_licence_log(self):
		entry = {"serial": "L-1", "method": "company", "mode": "demo", "start": "2027-01-01", "expiry": "2027-01-31",
		         "grace_weeks": 1, "issued_at": "2027-01-01T09:00:00Z", "issuer": "ops", "kid": "k1", "sha256": "ab" * 32,
		         "requested_by": "Gabriel"}
		d = pathlib.Path(tempfile.mkdtemp())
		(d / "tenants").mkdir()
		for stem, text in GOOD.items():
			(d / "tenants" / f"{stem}.yaml").write_text(textwrap.dedent(text))
		(d / "platform.yaml").write_text("reserved_domains: []")
		registry.append_licence("alpha", entry, d / "tenants")
		registry.append_licence("alpha", dict(entry, serial="L-2", mode="perpetual", expiry=None), d / "tenants")
		log = registry.load(d / "tenants", d / "platform.yaml", committed={})["alpha"]["licences"]
		self.assertEqual([e["serial"] for e in log], ["L-1", "L-2"])
		self.assertEqual(log[0]["sha256"], "sha256:" + "ab" * 32)
		before = (d / "tenants" / "alpha.yaml").read_text()
		with self.assertRaises(registry.RegistryError):
			registry.append_licence("alpha", dict(entry, serial="L-2"), d / "tenants")
		self.assertEqual((d / "tenants" / "alpha.yaml").read_text(), before)  # a refused entry leaves the file as it was
		bad = self.change("alpha", "status: active\n", "status: active\nlicences: [{serial: L-9}]\n")
		self.assertIn("licences[0] must have exactly the keys", self.problems(bad))

	def test_site_map_only_this_bench_and_no_default_tenant(self):
		text = registry.site_map(self.registry(GOOD), "billing-main")
		self.assertIn('default "";', text)
		self.assertIn("\talpha.example.com\talpha.example.com;", text)
		self.assertIn("\twww.alpha.example.com\talpha.example.com;", text)
		self.assertIn("\tbeta.example.com\tbeta.example.com;", text)
		self.assertNotIn("gamma", text)

	def test_real_registry_is_valid(self):
		t = registry.load()
		self.assertEqual({t[k]["short_code"] for k in t}, {"DEM", "RNT"})
		self.assertEqual({t[k]["payments"].get("provider") for k in t}, {"paystack"})


if __name__ == "__main__":
	unittest.main()
