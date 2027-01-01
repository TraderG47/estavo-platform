"""The practice site's safety check (estate_ops/training.py)."""
import frappe
from frappe.tests import IntegrationTestCase

from estate_ops import training
from estate_ops.utils.estate_test_fixtures import make_company


class TestTraining(IntegrationTestCase):
	def setUp(self):
		self.company = make_company()
		self._conf = frappe.conf.get("estavo_staging")
		frappe.conf.estavo_staging = 1
		frappe.db.savepoint("training")

	def tearDown(self):
		frappe.conf.estavo_staging = self._conf
		frappe.db.rollback(save_point="training")

	def contact(self, email=None, phone=None):
		customer = frappe.get_doc({"doctype": "Customer", "customer_name": "Practice Person", "customer_type": "Individual"}).insert(ignore_permissions=True)
		doc = frappe.get_doc({"doctype": "Contact", "first_name": "Practice", "links": [{"link_doctype": "Customer", "link_name": customer.name}]})
		if email:
			doc.append("email_ids", {"email_id": email, "is_primary": 1})
		if phone:
			doc.append("phone_nos", {"phone": phone, "is_primary_phone": 1})
		doc.insert(ignore_permissions=True)

	def test_it_refuses_anywhere_but_a_staging_site(self):
		frappe.conf.estavo_staging = 0
		with self.assertRaises(frappe.PermissionError):
			training.prepare()
		with self.assertRaises(frappe.PermissionError):
			training.audit()

	def test_prepare_switches_notifications_off_and_reports_clean(self):
		frappe.db.set_value("Estate Settings", self.company, "notifications_enabled", 1)
		self.assertIn(self.company, training.audit()["notifications_on"])
		out = training.prepare()
		self.assertFalse(frappe.db.get_value("Estate Settings", self.company, "notifications_enabled"))
		self.assertEqual(out["notifications_on"], [])  # every estate on the site

	def test_a_real_looking_address_or_a_phone_number_on_a_resident_fails_the_audit(self):
		before = training.prepare()["real_emails"]
		self.contact(email="ada.demo1@demo.estavo.invalid")
		self.assertEqual(training.audit()["real_emails"], before)  # a never-delivered address is fine
		self.contact(email="someone@gmail.com")
		out = training.audit()
		self.assertEqual((out["ok"], out["real_emails"]), (False, before + 1))

	def test_a_phone_number_fails_the_audit(self):
		before = training.prepare()["phones"]
		self.contact(phone="+2348012345678")
		out = training.audit()
		self.assertEqual((out["ok"], out["phones"]), (False, before + 1))
