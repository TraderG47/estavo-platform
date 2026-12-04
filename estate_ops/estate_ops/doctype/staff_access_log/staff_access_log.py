import frappe
from frappe.model.document import Document


class StaffAccessLog(Document):
	"""Append-only: rows are written by portal.staff_access and never edited or deleted."""

	def on_trash(self):
		frappe.throw("Staff access log entries cannot be deleted.")

	def before_save(self):
		if not self.is_new():
			frappe.throw("Staff access log entries cannot be edited.")
