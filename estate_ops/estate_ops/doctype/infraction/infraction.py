import frappe
from frappe.model.document import Document
from frappe.utils import flt

from estate_ops.billing import infraction


class Infraction(Document):
	def validate(self):
		if self.is_new():
			self.proposed_by = frappe.session.user
			self.status = "Proposed"
		elif self.status != "Proposed" and self.has_value_changed("amount"):
			frappe.throw("An approved or rejected fine cannot be changed.")
		self.company = frappe.db.get_value("Unit", self.unit, "company")
		if not flt(self.amount) and self.offence_type:
			self.amount = frappe.db.get_value("Infraction Type", self.offence_type, "default_amount")
		if flt(self.amount) <= 0:
			frappe.throw("The fine amount must be more than zero.")
		self.responsible_as = infraction.role_of(self.unit, self.responsible_customer)
		if self.is_new():
			infraction.guard("Propose fine", self)

	def on_trash(self):
		if self.status == "Approved":
			frappe.throw("An approved fine has an invoice and cannot be deleted.")
