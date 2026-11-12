import frappe
from frappe.model.document import Document
from frappe.utils import now_datetime


class GatewayTransaction(Document):
	"""Every payment attempt, kept for good (never deleted by the app): linked to its Customer and Unit, with
	both references and the time of every status change (PENDING, MISMATCH, SUCCESS, EXPIRED, FAILED, NEEDS_REVIEW)."""

	def validate(self):
		# the Squad profiling check ("Off (profiling check)") is the only attempt that belongs to nobody
		if not str(self.payment_mode or "").startswith("Off") and not (self.customer and self.unit):
			frappe.throw("A gateway transaction must be linked to a Customer and a Unit.")

	def after_insert(self):
		note = (self.last_error or "")[:140] if self.status == "FAILED" else None
		add_history(self.name, self.status, note)


def add_history(name: str, status: str, note: str | None = None) -> None:
	"""Append one timestamped row to the status history. Written straight to the child table, so it also works
	from the code paths that update a session with `db_set` / `set_value`."""
	frappe.get_doc(
		{
			"doctype": "Gateway Status Change", "parent": name, "parenttype": "Gateway Transaction", "parentfield": "status_history",
			"status": status, "changed_on": now_datetime(), "changed_by": frappe.session.user, "note": note or None,
			"idx": frappe.db.count("Gateway Status Change", {"parent": name}) + 1,
		}
	).db_insert()
