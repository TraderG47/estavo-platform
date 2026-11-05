import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_datetime, now_datetime

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting


class AccessCode(Document):
	def before_validate(self):
		if self.is_new():
			self.status = "Active"
			self.uses_count = 0
			self.valid_from = self.valid_from or now_datetime()
			if self.code_type == "Standard":
				self.max_uses = 1
			if not self.valid_to:
				from estate_ops.access.service import standard_default_validity

				company = frappe.db.get_value("Unit", self.unit, "company")
				self.valid_to = frappe.utils.add_to_date(
					self.valid_from, minutes=standard_default_validity(company)
				)
			if not self.code:
				from estate_ops.access.service import _new_code_digits

				self.code = _new_code_digits()
			if not self.issued_by and not self.requested_by:
				self.issued_by = frappe.session.user

	def validate(self):
		company = frappe.db.get_value("Unit", self.unit, "company")
		self.company = company
		span = get_datetime(self.valid_to) - get_datetime(self.valid_from)
		if span.total_seconds() <= 0:
			frappe.throw(_("Valid to must be after valid from."))

		if self.code_type == "Standard":
			if self.max_uses != 1:
				frappe.throw(_("A Standard code allows exactly one use."))
			if span.total_seconds() > 86400:
				frappe.throw(_("A Standard code can be valid for at most 1 day."))
		else:
			max_uses = int(get_setting(company, "special_code_max_uses"))
			max_days = int(get_setting(company, "special_code_max_validity_days"))
			if not 1 <= int(self.max_uses or 0) <= max_uses:
				frappe.throw(_("A Special code allows between 1 and {0} uses.").format(max_uses))
			if span.total_seconds() > max_days * 86400:
				frappe.throw(_("A Special code can be valid for at most {0} days.").format(max_days))
			if self.is_new() and self.requested_by:
				row = frappe.db.get_value(
					"Unit Occupant",
					{"parent": self.unit, "contact": self.requested_by, "parenttype": "Unit"},
					"can_generate_special_codes",
				)
				if not row:
					frappe.throw(_("You're not authorised for special codes. Contact the estate manager."))
