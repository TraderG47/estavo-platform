import frappe
from frappe.model.document import Document


class QuitNotice(Document):
	def on_trash(self):
		frappe.throw("A quit notice is a record and cannot be deleted: a notice that will not go ahead is withdrawn.")
