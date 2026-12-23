import frappe
from frappe.model.document import Document


class LicenceUnitMonth(Document):
	"""Written by estate_ops.licensing.units only; never edited or deleted from the desk."""

	def validate(self):
		if not self.is_new() and not frappe.flags.in_units_job:
			frappe.throw("A month's unit counts are kept by the platform and cannot be edited.")

	def on_trash(self):
		if not frappe.flags.in_test:
			frappe.throw("A month's unit counts cannot be deleted.")
