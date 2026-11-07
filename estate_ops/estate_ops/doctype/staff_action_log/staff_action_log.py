import frappe
from frappe.model.document import Document


class StaffActionLog(Document):
	"""Append-only: rows are written by portal.self_dealing and never edited or deleted."""

	def on_trash(self):
		frappe.throw("Staff action log entries cannot be deleted.")

	def before_save(self):
		if not self.is_new():
			frappe.throw("Staff action log entries cannot be edited.")
