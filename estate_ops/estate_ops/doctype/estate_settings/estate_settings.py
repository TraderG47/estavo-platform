import frappe
from frappe.model.document import Document

DEFAULTS = {
	"late_after_months": 3,
	"reactivation_min_percent": 50,
	"pre_due_reminder_days": 7,
	"overdue_reminder_days": "1,15",
	"lawma_reminder_days": 7,
	"billing_enabled": 0,
	"verification_expiry_hours": 24,
	"max_code_requesters_per_unit": 3,
	"special_code_max_validity_days": 10,
	"special_code_max_uses": 12,
	"standard_code_validity_options": "15 min\n20 min\n1 hr\n6 hr\n1 day",
	"standard_code_default_validity": "1 hr",
	"escalate_suspended_to_owner": 1,
	"notifications_enabled": 0,
	"former_resident_retention_years": 10,
}


class EstateSettings(Document):
	def on_update(self):
		from estate_ops.billing.setup import apply_access_code_account

		if self.has_value_changed("access_code_income_treatment"):
			apply_access_code_account(self.company)


def get_setting(company: str, fieldname: str):
	"""Returns an Estate Settings value for a Company, falling back to the
	documented default if no Estate Settings row exists yet for it (so a
	newly-added estate isn't broken before anyone fills this in)."""
	value = frappe.db.get_value("Estate Settings", company, fieldname)
	if value not in (None, ""):
		return value
	return DEFAULTS.get(fieldname)
