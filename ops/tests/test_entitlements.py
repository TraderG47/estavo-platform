"""Signed entitlements (spec 8.3) without Frappe: signing, forgery, wrong site, no confusion with a licence; the log."""
import copy
import pathlib
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import registry  # noqa: E402
from estate_ops.feature_list import BASE, FEATURES  # noqa: E402
from estate_ops.licensing import core, entitlements  # noqa: E402

SITE = "demo.example.com"


def payload(**kw):
	p = {"v": 1, "type": "entitlements", "kid": "k1", "serial": "E-20261218-DEM-abc123", "tenant": "demo", "site": SITE,
		"short_code": "DEM", "grants": ["access_codes", "levies"], "issued_at": "2026-12-18T00:00:00Z", "issuer": "test"}
	p.update(kw)
	return p


class Entitlements(unittest.TestCase):
	def setUp(self):
		self.key = Ed25519PrivateKey.generate()
		self.keys = {"k1": core.public_key_b64(self.key)}

	def test_a_genuine_document_verifies_for_its_site_only(self):
		doc = entitlements.sign(payload(), self.key)
		self.assertEqual(entitlements.verify(doc, self.keys, site=SITE)["grants"], ["access_codes", "levies"])
		with self.assertRaises(entitlements.EntitlementsInvalid):
			entitlements.verify(doc, self.keys, site="other.example.com")

	def test_a_forged_or_altered_document_is_rejected(self):
		doc = entitlements.sign(payload(), self.key)
		altered = copy.deepcopy(doc)
		altered["payload"]["grants"] = ["access_codes", "fines", "levies"]
		with self.assertRaises(entitlements.EntitlementsInvalid):
			entitlements.verify(altered, self.keys, site=SITE)
		forged = entitlements.sign(payload(), Ed25519PrivateKey.generate())  # someone else's key, same kid
		with self.assertRaises(entitlements.EntitlementsInvalid):
			entitlements.verify(forged, self.keys, site=SITE)
		with self.assertRaises(entitlements.EntitlementsInvalid):
			entitlements.verify("not json", self.keys, site=SITE)

	def test_a_licence_never_passes_as_entitlements_nor_the_reverse(self):
		licence = core.sign({"v": 1, "kid": "k1", "serial": "L-1", "tenant": "demo", "site": SITE, "short_code": "DEM",
			"method": "company", "mode": "term", "start": "2027-01-01", "expiry": "2028-01-01", "grace_weeks": 2,
			"issued_at": "2026-12-18T00:00:00Z", "issuer": "test"}, self.key)
		with self.assertRaises(entitlements.EntitlementsInvalid):
			entitlements.verify(licence, self.keys, site=SITE)
		with self.assertRaises(core.LicenceInvalid):
			core.verify(entitlements.sign(payload(), self.key), self.keys, site=SITE)

	def test_grants_are_sorted_unique_feature_keys(self):
		for bad in (["levies", "access_codes"], ["levies", "levies"], ["Bad Key"], "levies"):
			with self.assertRaises(entitlements.EntitlementsInvalid):
				entitlements.sign(payload(grants=bad), self.key)

	def test_every_base_set_is_declared(self):
		for kind, keys in BASE.items():
			self.assertLessEqual(keys, set(FEATURES), kind)


class EntitlementsLog(unittest.TestCase):
	def setUp(self):
		self.tmp = pathlib.Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.tmp, True)
		(self.tmp / "tenants").mkdir()
		shutil.copy(registry.PLATFORM, self.tmp / "platform.yaml")
		shutil.copy(registry.TENANTS / "demo-estate.yaml", self.tmp / "tenants" / "demo-estate.yaml")

	def entry(self, serial, grants):
		return {"serial": serial, "grants": grants, "issued_at": "2026-12-18T00:00:00Z", "issuer": "test", "kid": "k1",
			"sha256": "0" * 64, "requested_by": "test"}

	def test_documents_are_logged_oldest_first_and_the_newest_counts(self):
		registry.append_entitlements("demo-estate", self.entry("E-1", ["levies"]), tenants_dir=self.tmp / "tenants")
		registry.append_entitlements("demo-estate", self.entry("E-2", ["access_codes", "levies"]), tenants_dir=self.tmp / "tenants")
		t = registry.load(self.tmp / "tenants", self.tmp / "platform.yaml", committed={})["demo-estate"]
		self.assertEqual([e["serial"] for e in t["entitlements"]][-2:], ["E-1", "E-2"])  # after any real entries the registry already logs
		self.assertEqual(registry.current_grants(t), ["access_codes", "levies"])

	def test_a_repeated_serial_is_refused_and_the_file_left_as_it_was(self):
		path = self.tmp / "tenants" / "demo-estate.yaml"
		registry.append_entitlements("demo-estate", self.entry("E-1", ["levies"]), tenants_dir=self.tmp / "tenants")
		before = path.read_text()
		with self.assertRaises(registry.RegistryError):
			registry.append_entitlements("demo-estate", self.entry("E-1", ["levies"]), tenants_dir=self.tmp / "tenants")
		self.assertEqual(path.read_text(), before)


if __name__ == "__main__":
	unittest.main()
