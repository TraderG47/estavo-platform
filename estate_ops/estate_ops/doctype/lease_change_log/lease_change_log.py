import frappe  # noqa: F401
from frappe.model.document import Document


class LeaseChangeLog(Document):
	def on_trash(self):
		frappe.throw("The lease change log is a record and cannot be deleted.")
