import frappe
from frappe.model.document import Document


class MasterActionLog(Document):
	"""Append-only: written by the platform (estate_ops.master), never edited or deleted on the estate."""

	def validate(self):
		if not self.is_new():
			frappe.throw("The Master Action Log cannot be edited.")

	def on_trash(self):
		frappe.throw("The Master Action Log cannot be deleted.")
