"""Features and entitlements on the site (spec 8.3)."""

from unittest.mock import patch

import frappe
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from frappe.tests import IntegrationTestCase

from estate_ops import features, services
from estate_ops.billing.setup import setup_billing
from estate_ops.licensing import core, entitlements, keys
from estate_ops.utils import lifecycle
from estate_ops.utils.estate_test_fixtures import make_company

COMPANY = "Features Test Estate"


class FeaturesBase(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		make_company(COMPANY)
		setup_billing(COMPANY)
		self.addCleanup(frappe.db.rollback)
		self.key = Ed25519PrivateKey.generate()
		p = patch.dict(keys.PUBLIC_KEYS, {"test-ent": core.public_key_b64(self.key)})
		p.start()
		self.addCleanup(p.stop)
		self.site_conf = {}
		p = patch.object(frappe, "get_site_config", side_effect=lambda *a, **kw: self.site_conf)
		p.start()
		self.addCleanup(p.stop)
		p = patch("frappe.installer.update_site_config", side_effect=lambda key, value, *a, **kw: self.site_conf.__setitem__(key, value))
		p.start()
		self.addCleanup(p.stop)
		features.clear_cache()
		self.addCleanup(features.clear_cache)
		only = patch.object(services, "any_enabled", side_effect=lambda code: services.service_enabled(COMPANY, code))
		only.start()
		self.addCleanup(only.stop)

	def install(self, grants, site=None, key=None):
		doc = entitlements.sign({"v": 1, "type": "entitlements", "kid": "test-ent", "serial": f"E-T-{frappe.generate_hash(length=6)}",
			"tenant": "t", "site": site or frappe.local.site, "short_code": "TST", "grants": sorted(grants),
			"issued_at": "2026-12-18T00:00:00Z", "issuer": "test"}, key or self.key)
		self.site_conf[features.CONF] = doc
		features.clear_cache()
		return doc


class TestEntitlements(FeaturesBase):
	def test_a_signed_document_decides_what_the_site_may_use(self):
		self.install(["levies"])
		self.assertTrue(features.feature_enabled("levies"))
		self.assertFalse(features.feature_enabled("access_codes"))
		self.assertFalse(services.service_enabled(COMPANY, "access_codes"))

	def test_a_new_feature_is_off_until_granted(self):
		self.install(sorted(features.base_set("estate")))
		with patch.dict(features.FEATURES, {"new_thing": frappe._dict(description="x", release="next", service=False)}):
			self.assertFalse(features.feature_enabled("new_thing"))
			self.install(sorted(features.base_set("estate")) + ["new_thing"])
			self.assertTrue(features.feature_enabled("new_thing"))

	def test_a_forged_or_foreign_document_grants_only_the_base_set_and_alerts_once(self):
		with patch.dict(frappe.local.conf, {"estavo_tenant_type": "rental"}), patch.object(frappe, "log_error") as log:
			self.install(sorted(features.FEATURES), key=Ed25519PrivateKey.generate())  # not our key
			self.assertEqual(features.granted(), features.base_set("rental"))
			features.clear_cache()
			self.install(sorted(features.FEATURES), site="another.example.com")  # another site's document
			self.assertEqual(features.granted(), features.base_set("rental"))
		self.assertEqual(log.call_count, 1)
		self.assertTrue(self.site_conf.get(features.CONF_INVALID_SINCE))
		self.install(sorted(features.FEATURES))  # a genuine document clears the alert state
		self.assertEqual(features.granted(), frozenset(features.FEATURES))
		self.assertFalse(self.site_conf.get(features.CONF_INVALID_SINCE))

	def test_an_estate_switch_cannot_turn_on_an_ungranted_service(self):
		self.install(["levies"])
		frappe.db.set_value("Estate Settings", COMPANY, "service_fines", 0)
		settings = frappe.get_doc("Estate Settings", COMPANY)
		settings.service_fines = 1
		with self.assertRaises(services.ServiceOff):
			settings.save()
		frappe.db.set_value("Estate Settings", COMPANY, "service_fines", 1)  # a database edit
		self.assertFalse(services.service_enabled(COMPANY, "fines"))
		with self.assertRaises(frappe.PermissionError):  # nor through the REST API's permission check
			services.require("fines", COMPANY)

	def test_the_older_switches_follow_the_grant(self):
		frappe.db.set_value("Estate Settings", COMPANY, {"enable_short_let": 1, "lawma_enabled": 1})
		self.install(sorted(features.base_set("estate")))
		self.assertTrue(lifecycle.is_enabled(COMPANY, "enable_short_let"))
		from estate_ops.estate_ops.doctype.estate_settings.estate_settings import lawma_enabled

		self.assertTrue(lawma_enabled(COMPANY))
		self.install(["levies"])
		self.assertFalse(lifecycle.is_enabled(COMPANY, "enable_short_let"))
		self.assertFalse(lawma_enabled(COMPANY))
		self.assertIn("LAWMA Fee", services.off_items(COMPANY))

	def test_revoking_keeps_the_data_and_granting_again_resumes(self):
		self.install(sorted(features.base_set("estate")))
		frappe.db.set_value("Estate Settings", COMPANY, "service_fines", 1)
		kind = frappe.get_doc({"doctype": "Infraction Type", "offence_type": f"Noise {frappe.generate_hash(length=5)}"})
		kind.insert(ignore_permissions=True)
		self.install(["levies"])
		self.assertIs(services.has_permission(kind), False)
		self.assertTrue(frappe.db.exists("Infraction Type", kind.name))  # kept
		self.install(sorted(features.base_set("estate")))
		self.assertIs(services.has_permission(kind), True)


class TestSubscriptionPage(FeaturesBase):
	def test_the_subscription_page_lists_the_grants_read_only(self):
		from estate_ops.licensing import api

		self.install(["fines", "levies"])
		frappe.db.set_value("Estate Settings", COMPANY, {"service_fines": 0, "service_levies": 1})
		with patch("estate_ops.branding.estate_company", return_value=COMPANY):
			status = api.get_status()
		self.assertEqual([(f["key"], f["on"]) for f in status["features"]], [("levies", True), ("fines", False)])
		self.assertNotIn(features.CONF, status)
