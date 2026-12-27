import frappe
from frappe.model.document import Document


class BuildingPayeeChange(Document):
	"""One line for each time a building's rent payee was set or changed: written by estate_ops.rentals.payee, never by hand, never edited or deleted."""

	def on_trash(self):
		frappe.throw("The payee log is a record and cannot be deleted.")
