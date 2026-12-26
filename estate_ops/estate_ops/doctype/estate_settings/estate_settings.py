import frappe
from frappe.model.document import Document

from estate_ops.utils import lifecycle

# What a NEW estate starts with when provisioning creates its Estate Settings (ops/provision/setup_tenant.py), where it differs from
# the DocType default that every existing estate keeps: LAWMA is off until Flexsource switches it on for that client (26 Dec).
NEW_ESTATE_VALUES = {"lawma_enabled": 0}

DEFAULTS = {
	"late_after_months": 3,
	"reactivation_min_percent": 50,
	"pre_due_reminder_days": 7,
	"overdue_reminder_days": "1,15",
	"lawma_enabled": 1,
	"default_gate": "",
	"notify_issuer_on_checkin": 1,
	"send_code_qr_on_whatsapp": 0,
	"guard_key_login_enabled": 0,
	"guard_inactivity_disable_days": 30,
	"guard_expunge_after_disabled_days": 90,
	"gate_record_retention_days": 365,
	"access_code_retention_days": 365,
	"announcement_requires_approval": 1,
	"announcement_default_visible_days": 90,
	"announcement_max_attachments": 5,
	"announcement_reminder_max_days": 14,
	"announcement_batch_per_minute": 60,
	"announcement_retention_days": 730,
	"gate_action_log_retention_years": 3,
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
	"payment_mode": "Off",
	"min_custom_payment": 1000,
	"advance_months_cap": 12,
	"transfer_session_minutes": 40,
	"gateway_surcharge_percent": 1,
	"gateway_surcharge_cap": 1000,
	"surcharge_vat_enabled": 1,
	"surcharge_vat_percent": 7.5,
	"webhook_rejection_alert_threshold": 10,
	"failed_link_alert_threshold": 10,
	"reconcile_enabled": 1,
	"reconcile_interval_minutes": 10,
	"reconcile_on_startup_and_deploy": 1,
	"reconcile_before_suspension_run": 1,
}


class EstateSettings(Document):
	def onload(self):
		from estate_ops import services

		self.set_onload("services", services.state(self.name))  # the form shows only entitled services

	def validate(self):
		self.validate_payments()
		self.validate_gate()
		self.validate_announcement_settings()
		lifecycle.validate_settings(self)

	def on_change(self):
		lifecycle.after_save(self)

	def validate_announcement_settings(self):
		"""Approval and the limits are the Estate Administrator's (spec addendum §6, 26 Dec); the Estate President's approval of a held change applies it."""
		before = self.get_doc_before_save()
		if not before or frappe.flags.estavo_approved or {"Estate Administrator", "System Manager"} & set(frappe.get_roles()):
			return
		for field in ("announcement_requires_approval", "announcement_default_visible_days", "announcement_max_attachments",
				"announcement_reminder_max_days", "announcement_batch_per_minute", "announcement_retention_days"):
			if str(self.get(field) or "") != str(before.get(field) or ""):
				frappe.throw("Only the Estate Administrator can change the announcement settings.", frappe.PermissionError)

	def validate_gate(self):
		if self.access_code_retention_days not in (None, "", 0) and int(self.access_code_retention_days) < 90:
			frappe.throw("Access codes must be kept for at least 90 days.")
		if self.gate_record_retention_days not in (None, "", 0) and int(self.gate_record_retention_days) < 365:
			frappe.throw("Gate keys and sessions must be kept for at least 365 days.")
		if self.gate_action_log_retention_years not in (None, "", 0) and int(self.gate_action_log_retention_years) < 1:
			frappe.throw("The gate action log must be kept for at least a year.")
		if int(self.guard_key_login_enabled or 0):
			before = self.get_doc_before_save()
			if not before or not int(before.guard_key_login_enabled or 0) or not self.guard_key_login_enabled_on:
				self.guard_key_login_enabled_on = frappe.utils.now_datetime()  # every guard's inactivity clock starts again

	def validate_payments(self):
		"""Payment mode must match the active account's environment (live money never runs on the
		sandbox key, nor the reverse), and the numbers must be sane."""
		months = 12 if self.advance_months_cap in (None, "") else int(self.advance_months_cap)
		minutes = 40 if self.transfer_session_minutes in (None, "") else int(self.transfer_session_minutes)
		if not 1 <= months <= 12:
			frappe.throw("Pay ahead: the most months must be between 1 and 12.")
		if not 15 <= minutes <= 480:
			frappe.throw("The payment window must be between 15 and 480 minutes.")
		if self.active_gateway_account and frappe.db.exists("Estate Payment Gateway", self.active_gateway_account):
			from estate_ops.payments import gateway as gateway_mod
			from estate_ops.payments.providers import provider_label

			provider = frappe.db.get_value("Estate Payment Gateway", self.active_gateway_account, "provider")
			low, high = gateway_mod.window_limits(provider)
			if not low <= minutes <= high:
				frappe.throw(f"The {provider_label(provider)} can only hold a transfer account open for {low} to {high} minutes. "
					f"Set the transfer window to a value in that range ({minutes} was entered), then select this gateway.")
		if not 0 <= float(self.gateway_surcharge_percent if self.gateway_surcharge_percent is not None else 1) < 100:
			frappe.throw("The processing fee percentage must be from 0 up to (not including) 100.")
		if float(self.gateway_surcharge_cap or 0) < 0 or float(self.min_custom_payment or 0) < 0:
			frappe.throw("The processing fee cap and the minimum payment cannot be negative.")
		if not 0 <= float(self.surcharge_vat_percent if self.surcharge_vat_percent is not None else 7.5) <= 100:
			frappe.throw("VAT on the fee must be between 0 and 100 percent.")
		if not 1 <= int(10 if self.webhook_rejection_alert_threshold in (None, "") else self.webhook_rejection_alert_threshold) <= 100000:
			frappe.throw("The webhook rejection alert threshold must be at least 1.")
		if not 1 <= int(10 if self.failed_link_alert_threshold in (None, "") else self.failed_link_alert_threshold) <= 100000:
			frappe.throw("The failed link alert threshold must be at least 1.")
		interval = 10 if self.reconcile_interval_minutes in (None, "") else int(self.reconcile_interval_minutes)
		if not 5 <= interval <= 1440:
			frappe.throw("Missed-payment checks: the interval must be from 5 to 1440 minutes.")
		mode = self.payment_mode or "Off"
		if mode == "Off":
			return
		if not self.active_gateway_account:
			frappe.throw(f"{mode} mode needs an active payment gateway account.")
		environment, enabled = frappe.db.get_value("Estate Payment Gateway", self.active_gateway_account, ["environment", "enabled"])
		if not enabled:
			frappe.throw("The active payment gateway account is disabled.")
		needed = {"Demo": "sandbox", "Live": "live"}[mode]
		if environment != needed:
			frappe.throw(f"{mode} mode needs a {needed} gateway account, but {self.active_gateway_account} is a {environment} account. "
				f"{'Live money can never run on the sandbox key' if mode == 'Live' else 'Demo can never run on a live key'}.")

	def on_update(self):
		from estate_ops.billing.setup import apply_access_code_account

		if self.has_value_changed("access_code_income_treatment"):
			apply_access_code_account(self.company)
		self.log_and_prepare_payments()
		self.log_flexsource_gates()
		self.log_income_treatment()

	GATES = (("notifications_enabled", "Automatic notifications"), ("billing_enabled", "Monthly billing"))

	def log_flexsource_gates(self):
		"""The go-live gates (set by Flexsource once the data is verified) are logged every time they change: who, when, from what."""
		before = self.get_doc_before_save()
		for field, label in self.GATES:
			old = int(before.get(field) or 0) if before else 0
			new = int(self.get(field) or 0)
			if old != new:
				from estate_ops import master

				master.log_action(f"{label} switched " + ("on" if new else "off"), target=self.company, details=f"{field} {old} -> {new}")

	def log_income_treatment(self):
		"""Whether the Access Code Service charge is owed to Flexsource is Flexsource's to set (Gabriel, 26 Dec); every change is logged."""
		before = self.get_doc_before_save()
		old = (before.get("access_code_income_treatment") if before else None) or "Estate income"
		new = self.get("access_code_income_treatment") or "Estate income"
		if old != new:
			from estate_ops import master

			master.log_action("Access-code charge treatment changed", target=self.company, details=f"{old} -> {new}")

	def log_and_prepare_payments(self):
		from estate_ops.payments import accounting, gateway

		before = self.get_doc_before_save()
		for field, label, default in (("payment_mode", "Payment mode", "Off"), ("active_gateway_account", "Active gateway account", None)):
			old = before.get(field) if before else default
			if (old or None) != (self.get(field) or None):
				gateway.log_change(f"{label} changed", old, self.get(field), self.get("active_gateway_account"), self.company)
		for field, label, default in (("reconcile_enabled", "Missed-payment checks on", 1), ("reconcile_interval_minutes", "Missed-payment check interval (minutes)", 10),
				("reconcile_on_startup_and_deploy", "Missed-payment check after restart/deploy", 1), ("reconcile_before_suspension_run", "Missed-payment check before the suspension run", 1)):
			old = before.get(field) if before else default
			old = default if old in (None, "") else int(old)
			new = default if self.get(field) in (None, "") else int(self.get(field))
			if old != new:  # who and when are on the Gateway Change Log row itself
				gateway.log_change(f"{label} changed", old, new, self.get("active_gateway_account"), self.company, notify=False)
		if self.active_gateway_account and frappe.db.exists("Estate Payment Gateway", self.active_gateway_account):
			accounting.ensure_for(self.company, self.active_gateway_account)
			accounting.attach_company(self.active_gateway_account, self.company)


@frappe.whitelist()
def missing_templates(company: str) -> list:
	"""[{"key", "label"}] for every message this estate sends with a WhatsApp template that Estate Settings does not name.
	Those messages are dropped (and logged as Skipped, with the reason) until the template is set."""
	frappe.has_permission("Estate Settings", "read", company, throw=True)
	from estate_ops.whatsapp.notify import messages_without_template

	return [{"key": key, "label": label} for key, label in messages_without_template(company)]


def lawma_enabled(company: str | None) -> bool:
	"""Is LAWMA (the garbage collection service, 8.1) granted to the site and switched on for this estate?
	(Estate Settings > LAWMA enabled; ON when nothing is stored.)"""
	from estate_ops import services

	if not services.entitled("garbage_collection"):
		return False
	if not company:
		return True
	return bool(int(get_setting(company, "lawma_enabled") or 0)) if frappe.db.exists("Estate Settings", company) else True


def get_setting(company: str, fieldname: str):
	"""Returns an Estate Settings value for a Company, falling back to the
	documented default if no Estate Settings row exists yet for it (so a
	newly-added estate isn't broken before anyone fills this in)."""
	value = frappe.db.get_value("Estate Settings", company, fieldname)
	if value not in (None, ""):
		return value
	return DEFAULTS.get(fieldname)
