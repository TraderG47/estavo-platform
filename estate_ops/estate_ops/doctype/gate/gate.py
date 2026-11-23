import frappe
from frappe import _
from frappe.model.document import Document


class Gate(Document):
	def validate(self):
		self.gate_name = (self.gate_name or "").strip()
		if not self.gate_name:
			frappe.throw(_("A gate needs a name."))
		if not self.is_new():
			previous = self.get_doc_before_save()
			if previous and previous.company != self.company and frappe.db.exists("Access Code Use", {"gate": self.name}):
				frappe.throw(_("This gate already has check-ins recorded. Switch it off instead of moving it to another estate."))
