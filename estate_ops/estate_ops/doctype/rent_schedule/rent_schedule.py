import frappe  # noqa: F401
from frappe.model.document import Document


class RentSchedule(Document):
	def on_trash(self):
		frappe.throw("A rent schedule row is a record and cannot be deleted: a period that will not be billed is marked Stopped.")
