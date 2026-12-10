from frappe.model.document import Document


class WhatsAppStatusEvent(Document):
	"""One status webhook from Meta (sent, delivered, read, failed), stored raw. An event that matches no message of ours is kept too
	(matched = 0). Raw events are kept 90 days (estate_ops.whatsapp.delivery.purge_old_events)."""
