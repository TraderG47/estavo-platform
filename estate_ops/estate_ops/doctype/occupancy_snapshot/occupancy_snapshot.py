import frappe
from frappe.model.document import Document


class OccupancySnapshot(Document):
	def on_trash(self):
		frappe.throw("A snapshot is a record of the month and cannot be deleted.")
