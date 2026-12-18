import frappe
from frappe.model.document import Document


class ManualGateEntry(Document):
	"""An entry let in without a code check while the licence is on hold (spec 9.2): written once, never edited."""

	def validate(self):
		if not self.is_new():
			frappe.throw("A manual gate entry cannot be edited.")

	def on_trash(self):
		frappe.throw("A manual gate entry cannot be deleted.")
