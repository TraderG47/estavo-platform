import frappe
from frappe.model.document import Document
from frappe.utils import flt

from estate_ops.billing import infraction


class Infraction(Document):
	def validate(self):
		if not self.is_new() and self.status != "Proposed":
			frappe.throw(f"A {self.status.lower()} fine cannot be changed. A declared fine is undone only by reversing it with a credit note.")
		if self.is_new():
			self.proposed_by = frappe.session.user
			self.status = "Proposed"
		self.company = frappe.db.get_value("Unit", self.unit, "company")
		if not (self.details or "").strip():
			frappe.throw("Say what happened.")
		if flt(self.amount) <= 0:
			frappe.throw("The fine amount must be more than zero.")
		self.responsible_as = infraction.role_of(self.unit, self.responsible_customer)
		infraction.guard("Propose fine" if self.is_new() else "Edit fine", self)

	def on_trash(self):
		if self.status in ("Declared", "Reversed"):
			frappe.throw("A declared fine has an invoice and cannot be deleted. Reverse it with a credit note instead.")
