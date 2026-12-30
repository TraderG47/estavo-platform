import frappe
from frappe.model.document import Document


class ExitCertificate(Document):
	def on_trash(self):
		frappe.throw("An exit certificate is a record and cannot be deleted: withdraw it.")
