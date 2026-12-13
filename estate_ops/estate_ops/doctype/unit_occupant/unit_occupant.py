from frappe.model.document import Document


class UnitOccupant(Document):
	@property
	def whatsapp_status(self):
		from estate_ops.whatsapp.optin import status_of

		return status_of(self.contact)
