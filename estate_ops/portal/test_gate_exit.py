"""Gate exit upgrades (browser addendum §7; the E- cases)."""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from estate_ops.access import gate
from estate_ops.portal import moveout
from estate_ops.portal.test_lifecycle import LifecycleBase


class TestExitAtTheGate(LifecycleBase):
	def completed(self):
		name = moveout.initiate(self.unit.name, self.row(self.primary).name, today())["name"]
		with patch("frappe.sendmail"):
			moveout.complete(name)
		return name

	def tearDown(self):
		super().tearDown()
		frappe.db.delete("Gate Exit Check", {"company": self.company})
		frappe.db.delete("Gate Exit Check", {"reference": "EXIT-2026-99999"})
		frappe.db.commit()

	def checks(self, **filters):
		return frappe.get_all("Gate Exit Check", filters=filters, fields=["request", "reference", "result", "guard", "gate_session"])

	def test_every_check_is_logged_matched_or_not(self):
		name = self.completed()
		gate.exit_check(name)
		gate.exit_check("exit-2026-99999")
		[good] = self.checks(request=name)
		self.assertEqual((good.result, good.guard, good.gate_session), ("Valid", "Administrator", None))
		[bad] = self.checks(reference="EXIT-2026-99999")  # no estate to name where there are several
		self.assertEqual((bad.request, bad.result), (None, "Not found"))

	def test_departure_is_recorded_once_and_tells_the_office(self):
		name = self.completed()
		staff = self.staff("Estate Office")
		with patch("frappe.sendmail") as mail:
			self.assertTrue(gate.record_departure(name)["ok"])
		sent = mail.call_args_list[0].kwargs
		self.assertIn(staff, sent["recipients"])
		self.assertIn("left at", sent["message"])
		row = frappe.db.get_value("Move Out Request", name, ["departed_on", "departed_by", "status"], as_dict=True)
		self.assertTrue(row.departed_on)
		self.assertEqual((row.departed_by, row.status), ("Administrator", "Completed"))
		with patch("frappe.sendmail") as mail:
			again = gate.record_departure(name)
		self.assertIn("Departure already recorded at", again["error"])
		mail.assert_not_called()
		self.assertTrue(gate.exit_check(name)["departed"])

	def test_departure_needs_a_form_that_is_still_valid(self):
		name = self.completed()
		frappe.db.set_value("Move Out Request", name, "expected_date", add_days(today(), -30))
		self.assertEqual(gate.record_departure(name), {"ok": False, "error": "Not valid today"})
		self.assertFalse(frappe.db.get_value("Move Out Request", name, "departed_on"))

	def test_the_form_holds_the_reference_as_text_not_an_address(self):
		name = self.completed()
		with patch.object(moveout, "_qr", return_value="data:x") as qr:
			moveout.exit_form_html(frappe.get_doc("Move Out Request", name))
		qr.assert_called_once_with(f"ESTAVO-EXIT:{name}")
