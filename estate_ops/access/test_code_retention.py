"""Access-code retention: old non-active codes are archived (encrypted, verified) and then deleted, in small batches."""

import gzip
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, now_datetime

from estate_ops.access import code_retention
from estate_ops.retention import archive
from estate_ops.utils.estate_test_fixtures import make_company, make_unit, set_estate_setting

COMPANY = "Code Retention Test Co"


class TestCodeRetention(IntegrationTestCase):
	def setUp(self):
		make_company(COMPANY)
		self.company = COMPANY
		if not frappe.db.exists("Estate Settings", self.company):
			frappe.get_doc({"doctype": "Estate Settings", "company": self.company}).insert(ignore_permissions=True)
		set_estate_setting(self, self.company, access_code_retention_days=365)
		self.unit = make_unit(self.company, unit_type="Standalone", building_type="Standalone")
		self.uploads = []
		patches = (patch.object(archive, "_config", return_value={"age_recipient": "x"}), patch.object(archive, "encrypt", side_effect=lambda d, _r: d),
			patch.object(frappe.db, "commit"))
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def tearDown(self):
		frappe.db.rollback()

	def code(self, status, days_ago, uses=0):
		doc = frappe.get_doc({"doctype": "Access Code", "code": frappe.generate_hash(length=8), "status": status, "company": self.company, "unit": self.unit.name,
			"code_type": "Standard", "visitor": "Test visitor", "valid_from": add_days(now_datetime(), -days_ago - 1), "valid_to": add_days(now_datetime(), -days_ago)})
		for _ in range(uses):
			doc.append("uses", {"used_on": now_datetime()})
		doc.flags.ignore_permissions = True
		doc.flags.ignore_validate = True
		doc.insert()
		frappe.db.set_value("Access Code", doc.name, {"status": status, "valid_to": add_days(now_datetime(), -days_ago)})  # the insert makes every new code Active
		return doc.name

	def purge(self, fail=False):
		upload = frappe.ValidationError("upload failed") if fail else None
		with patch.object(archive, "upload_and_verify", side_effect=upload or (lambda key, data: self.uploads.append((key, data)))):
			code_retention.purge()

	def test_old_non_active_codes_are_archived_then_deleted_and_the_rest_kept(self):
		old = [self.code("Expired", 400, uses=2), self.code("Cancelled", 500), self.code("Used", 366)]
		keep = [self.code("Expired", 100), self.code("Active", 800)]
		self.purge()
		for name in old:
			self.assertFalse(frappe.db.exists("Access Code", name), name)
			self.assertFalse(frappe.db.exists("Access Code Use", {"parent": name}))
		for name in keep:
			self.assertTrue(frappe.db.exists("Access Code", name), name)
		exported = "".join(gzip.decompress(d).decode() for key, d in self.uploads if "/codes/" in key)
		for name in old:
			self.assertIn(name, exported)
		for name in keep:
			self.assertNotIn(name, exported)
		self.assertTrue([1 for key, _d in self.uploads if "/uses/" in key])

	def test_a_failed_upload_deletes_nothing(self):
		name = self.code("Expired", 400, uses=1)
		with self.assertRaises(frappe.ValidationError):
			self.purge(fail=True)
		self.assertTrue(frappe.db.exists("Access Code", name))
		self.assertTrue(frappe.db.exists("Access Code Use", {"parent": name}))

	def test_each_night_takes_only_a_small_batch(self):
		names = [self.code("Expired", 400) for _ in range(5)]
		with patch.object(code_retention, "BATCH", 2):
			self.purge()
		self.assertEqual(sum(1 for n in names if frappe.db.exists("Access Code", n)), 3)

	def test_the_retention_days_setting_is_used_and_cannot_go_below_90(self):
		name = self.code("Expired", 100)
		set_estate_setting(self, self.company, access_code_retention_days=90)
		self.purge()
		self.assertFalse(frappe.db.exists("Access Code", name))
		doc = frappe.get_doc("Estate Settings", self.company)
		doc.access_code_retention_days = 30
		with self.assertRaisesRegex(frappe.ValidationError, "at least 90"):
			doc.save(ignore_permissions=True)
