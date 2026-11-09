from frappe.model.document import Document


class InfractionType(Document):
	"""An optional tag on an Infraction, for grouping fines in reports. It carries no amount."""
