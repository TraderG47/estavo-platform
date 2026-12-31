app_name = "estate_ops"
app_title = "Estate Ops"
app_home = "/desk/estate"
# Shows Estate Ops on the desk's apps screen and dock (Frappe v16); the entries are in dock/estate_ops/estate_ops.json.
add_to_apps_screen = [
	{
		"name": "estate_ops",
		"title": "ESTAVO",
		"route": app_home,
		"has_permission": "estate_ops.portal.workspaces.check_app_permission",
		"sequence_id": 0,
	}
]
app_publisher = "Flexsource"
app_description = "ESTAVO: estate management, billing and resident services"
app_email = "support@estavo.example"
app_license = "mit"

after_install = "estate_ops.install.after_install"

doctype_js = {"Contact": "public/js/contact.js", "Estate Settings": "public/js/estate_settings.js", "Estate Notice": "public/js/estate_notice.js",
	"Lease": "public/js/lease.js", "Renter Application": "public/js/renter_application.js", "Sales Invoice": "public/js/sales_invoice_rent.js", "Rent Handover": "public/js/rent_handover.js", "Rent Review": "public/js/rent_review.js", "Renewal Offer": "public/js/renewal_offer.js", "Quit Notice": "public/js/quit_notice.js", "Lease Move Out": "public/js/lease_move_out.js", "Exit Certificate": "public/js/exit_certificate.js", "Unit": "public/js/unit_internet.js"}
doctype_list_js = {"Contact": "public/js/contact_list.js", "Renter Application": "public/js/renter_application_list.js"}

before_tests = "estate_ops.utils.test_guard.before_tests"
after_migrate = ["estate_ops.utils.fixture_perms.remove_duplicate_rows", "estate_ops.utils.fiscal.ensure", "estate_ops.sso.console_after_migrate", "estate_ops.branding.ensure_mail_defaults", "estate_ops.master.ensure_master_user", "estate_ops.utils.system_user.ensure", "estate_ops.payments.setup.after_migrate", "estate_ops.whatsapp.template_api.after_migrate", "estate_ops.portal.resident_site.disable_default_portal_menu", "estate_ops.portal.issues.backfill_customers", "estate_ops.auditor.setup.after_migrate", "estate_ops.staff_2fa.apply", "estate_ops.script_lockdown.apply", "estate_ops.check_account.apply", "estate_ops.portal.workspaces.apply_to_all_staff", "estate_ops.access.guard_keys.check_session_expiry", "estate_ops.portal.brand.set_splash_image", "estate_ops.services.apply_visibility"]

scheduler_events = {
	"hourly": [
		"estate_ops.auditor.setup.disable_expired",
		"estate_ops.licensing.credit.hourly",
		"estate_ops.whatsapp.verification.check_verification_timeouts",
	],
	"daily": [
		"estate_ops.utils.fiscal.ensure",
		"estate_ops.licensing.jobs.daily",
		"estate_ops.rentals.leases.daily",
		"estate_ops.netavo.service.daily",
		"estate_ops.rentals.applications.daily",
		"estate_ops.rentals.invoicing.daily",
		"estate_ops.licensing.units.daily",
		"estate_ops.portal.escalation.notify_owners_of_suspensions",
		"estate_ops.retention.jobs.flag_retention_due",
		"estate_ops.whatsapp.notify.send_payment_reminders",
		"estate_ops.billing.reminders.run_daily",
		"estate_ops.billing.presuspension.run_daily",
		"estate_ops.billing.suspension.run_daily_recovery",
		"estate_ops.portal.issues.close_resolved_issues",
		"estate_ops.portal.link_log.purge_old_traces",
		"estate_ops.portal.moveout.remind_landlords",
		"estate_ops.billing.transfers.remind_refunds",
		"estate_ops.access.guard_admin.run_daily",
	],
	"monthly": [
		"estate_ops.whatsapp.notify.send_monthly_statements",
	],
	"cron": {
		# Check-in notices that failed to send: retry with backoff (1, 5, 15 minutes), at most 3 retries.
		# ... and gate keys and sessions that have run out.
		"* * * * *": ["estate_ops.access.checkin_notice.retry_failed", "estate_ops.access.guard_keys.expire_due", "estate_ops.announcements.service.process_due"],
		# The gate summary at the end of the day; old gate records exported and removed at night.
		"55 23 * * *": ["estate_ops.access.guard_admin.send_daily_summary"],
		"20 2 * * *": ["estate_ops.access.guard_admin.purge", "estate_ops.access.code_retention.purge", "estate_ops.announcements.service.archive_old"],
		# Template review status from Meta (fills Estate Settings on approval).
		"0 */6 * * *": ["estate_ops.whatsapp.template_api.sync_statuses"],
		# The 1st: raise the month's invoices first, then check who is now late.
		"0 0 1 * *": ["estate_ops.billing.monthly.run_for_enabled_estates"],
		"30 0 1 * *": ["estate_ops.billing.suspension.run_monthly_check"],
		# 08:00 daily: LAWMA defaulter list / reminders / manager updates (day-of-month logic inside).
		"0 8 * * *": ["estate_ops.billing.lawma.run_daily"],
		# Every 5 minutes: Access Codes past valid_to -> Expired; held units whose lift invoice is paid are restored.
		# 01:00 daily (after the billing run on the 1st): move-outs completed ahead of their date take effect.
		"0 1 * * *": ["estate_ops.portal.moveout.apply_due"],
		# Payments: verify sessions past their expiry through estavo-hooks (missed webhooks), retry unposted payments.
		"*/5 * * * *": ["estate_ops.access.service.expire_codes", "estate_ops.access.hold.restore_paid", "estate_ops.payments.jobs.scheduled_reconcile"],
		"*/10 * * * *": ["estate_ops.payments.jobs.retry_unposted", "estate_ops.utils.redact.scrub_sent_email"],
		# 07:30 daily: the Finance Office's list of unpaid/mismatched sessions.
		"30 7 * * *": ["estate_ops.payments.jobs.daily_report"],
		# Hourly: failed WhatsApp sends not yet reported go to the System Managers in one email (nothing new, nothing sent).
		"0 * * * *": ["estate_ops.whatsapp.delivery.send_failure_digest", "estate_ops.announcements.service.send_due_reminders"],
	},
}

website_route_rules = [
	{"from_route": "/my-estate/receipt/<payment>", "to_route": "my-estate/receipt"},
	{"from_route": "/p/<token>", "to_route": "my-estate/paylink"},
	{"from_route": "/my-estate/issues/<issue>", "to_route": "my-estate/issue"},
	{"from_route": "/i/<token>", "to_route": "my-estate/issuelink"},
	{"from_route": "/n/<token>", "to_route": "my-estate/noticelink"},
	{"from_route": "/l/<token>", "to_route": "my-estate/loginlink"},
	{"from_route": "/rent-apply/<token>", "to_route": "rentapply"},
	{"from_route": "/rent-review/<token>", "to_route": "rentreview"},
	{"from_route": "/renewal-offer/<token>", "to_route": "renewaloffer"},
	{"from_route": "/quit-notice/<token>", "to_route": "quitnotice"},
	{"from_route": "/exit-check/<code>", "to_route": "exitcheck"},
]

# Login landing page by role set (not by Role.home_page, which can't express
# "only Security Gate"). See portal/landing.py.
get_website_user_home_page = "estate_ops.portal.landing.get_home_page"

override_whitelisted_methods = {
	"frappe.email.get_contact_list": "estate_ops.email_filter.get_contact_list",
	# Failed password and login links are recorded, then core answers as before (portal/link_log.py).
	"frappe.core.doctype.user.user.update_password": "estate_ops.portal.link_log.update_password",
	"frappe.www.login.login_via_key": "estate_ops.portal.link_log.login_via_key",
}

override_doctype_dashboards = {
	"Customer": ["estate_ops.payments.dashboard.customer"],
	"Unit": ["estate_ops.payments.dashboard.unit"],
}

doc_events = {
	"*": {
		"before_insert": "estate_ops.utils.test_guard.before_insert",
	},
	"Contact": {
		"before_insert": "estate_ops.whatsapp.contacts.block_duplicate_contact",
		"validate": ["estate_ops.access.guard_keys.on_contact_validate", "estate_ops.announcements.tags.check_and_log"],
		"on_update": "estate_ops.whatsapp.verification.on_contact_update",
	},
	"Gate Guard": {"validate": "estate_ops.announcements.tags.check_and_log"},
	# a guard's number never belongs to a resident or landlord (browser addendum §3.12)
	"Unit": {"validate": ["estate_ops.access.guard_keys.on_unit_validate", "estate_ops.approvals.unit_validate"],
	         "after_insert": "estate_ops.licensing.units.on_unit_change", "on_update": "estate_ops.licensing.units.on_unit_change"},
	"Estate Settings": {"validate": ["estate_ops.approvals.estate_settings_validate", "estate_ops.services.validate_settings"], "on_update": ["estate_ops.branding.sync_site", "estate_ops.services.on_settings_update", "estate_ops.whatsapp.balance_catchup.on_settings_update"]},
	"Building": {"validate": "estate_ops.access.guard_keys.on_building_validate"},
	"System Settings": {"validate": "estate_ops.access.guard_keys.on_system_settings_validate"},
	"Email Queue": {
		"before_insert": ["estate_ops.email_filter.strip_placeholder_recipients", "estate_ops.utils.redact.flag_email", "estate_ops.branding.apply_sender_name"],
	},
	"User": {
		"after_insert": "estate_ops.portal.user_scoping.apply_company_user_permission",
		"on_update": ["estate_ops.portal.user_scoping.apply_company_user_permission", "estate_ops.portal.workspaces.apply_to_user", "estate_ops.auditor.setup.apply_to_user"],
		"validate": ["estate_ops.portal.accounts_policy.validate_user", "estate_ops.auditor.setup.validate_user"],
	},
	"Payment Entry": {
		"before_validate": ["estate_ops.payments.processing.payment_entry_reference_required", "estate_ops.billing.allocation.auto_allocate"],
		"validate": "estate_ops.payments.processing.payment_entry_validate",
		"before_submit": ["estate_ops.portal.self_dealing.payment_entry", "estate_ops.approvals.payment_entry_before_submit"],
		"before_cancel": "estate_ops.portal.self_dealing.payment_entry",
		"on_submit": [
			"estate_ops.portal.archive.on_payment_entry_submit",
			"estate_ops.whatsapp.notify.on_payment_submit",
			"estate_ops.billing.suspension.on_payment",
			"estate_ops.access.hold.on_payment",
		],
	},
	"Sales Invoice": {
		"on_submit": "estate_ops.whatsapp.notify.on_invoice_submit",
		"before_submit": ["estate_ops.portal.self_dealing.sales_invoice_submit", "estate_ops.approvals.sales_invoice_before_submit"],
		"before_cancel": "estate_ops.portal.self_dealing.sales_invoice_cancel",
		"validate": "estate_ops.portal.self_dealing.sales_invoice_amend",
	},
	"Journal Entry": {
		"on_submit": "estate_ops.access.hold.on_journal_entry",
		"before_submit": "estate_ops.portal.self_dealing.journal_entry",
		"before_cancel": "estate_ops.portal.self_dealing.journal_entry",
	},
	"Customer": {
		"validate": "estate_ops.portal.self_dealing.customer_override",
	},
	"Issue": {
		"before_insert": "estate_ops.portal.issues.default_raised_via",
		"validate": "estate_ops.portal.issues.stamp_resolved",
		"on_update": "estate_ops.whatsapp.notify.on_issue_update",
	},
	"Communication": {
		"after_insert": "estate_ops.portal.issues.on_staff_reply",
	},
}

# Secrets are never stored in clear: every log passes through utils/redact.py before it is saved.
for _log in ("WhatsApp Message Log", "Estate Notification Log", "WhatsApp Status Event", "Gateway Event", "Error Log", "Web Page View", "Activity Log", "Access Log", "Route History"):
	_events = doc_events.setdefault(_log, {})
	_have = _events.get("validate") or []
	_events["validate"] = ([_have] if isinstance(_have, str) else _have) + ["estate_ops.utils.redact.redact_doc"]
del _log, _events, _have

# How long our logs are kept: the defaults; the figures in force are in Log Settings (a fixture here).
default_log_clearing_doctypes = {
	"WhatsApp Status Event": 60,
	"WhatsApp Message Log": 90,
	"Estate Notification Log": 365,
	"Gateway Event": 365,
}

fixtures = [
	{"doctype": "Log Settings"},
	{
		"doctype": "Custom Field",
		"filters": [
			[
				"name",
				"in",
				[
					"Contact-estate_tags",
				"Customer-estate_status_override",
					"User-default_gate",
					"User-auditor_expires_on",
					"Customer-estate_status_reason",
					"Customer-virtual_account_number",
					"Customer-virtual_account_bank",
					"Customer-virtual_account_name",
					"Customer-moved_out",
					"Subscription-unit",
					"User-estate_company",
					"User-is_placeholder_email",
					"Contact-estate_resident_status",
					"Contact-estate_move_out_date",
					"Contact-estate_retention_review_due",
					"Contact-estate_anonymised",
					"Contact-staff_user",
					"Contact-estate_details_incomplete",
					"Contact-verification_denied_on",
					"Contact-verification_denied_number",
					"Contact-verification_block_reason",
					"Contact-whatsapp_messaged_number",
					"Contact-whatsapp_messaged_on",
					"Contact-whatsapp_optin_number",
					"Contact-whatsapp_opted_in_on",
					"Contact-owner_prompt_sent_on",
					"Contact-owner_prompt_count",
					"Sales Invoice-unit",
					"Sales Invoice-building",
					"Sales Invoice-billing_month",
					"Sales Invoice-charge_kind",
					"Sales Invoice-levy_run",
					"Sales Invoice-rent_schedule",
					"Sales Invoice-rent_late_fee",
					"Sales Invoice-use_and_occupation",
					"Sales Invoice-uo_notice",
					"Sales Invoice-uo_period",
					"Sales Invoice-infraction",
					"Payment Entry-gateway_account",
					"Payment Entry-gateway_environment",
					"Payment Entry-gateway_payment_mode",
					"Payment Entry-gateway_reference",
					"Payment Entry-gateway_section",
					"Payment Entry-gateway_transaction",
					"Payment Entry-gateway_our_reference",
					"Payment Entry-gateway_sender_name",
					"Payment Entry-gateway_sender_bank",
					"Payment Entry-unit",
					"Customer-estate_former_resident_debt",
					"Item-vat_applicable",
					"Item-vat_pricing",
					"Issue-estate_category",
					"Issue-raised_via",
					"Issue-resolved_on",
					"Activity Log-estate_user_agent",
					"Item-estate_access_code_charge",
					"Sales Invoice-estate_access_hold",
					"Journal Entry Account-unit",
					"Journal Entry Account-building",
				],
			]
		],
	},
	{"doctype": "Number Card", "filters": [["name", "in", ["Occupied units", "Units in Grace", "Units Suspended", "Active codes today", "Open issues", "Billed this month", "Collected this month", "Outstanding estate charges", "Outstanding LAWMA", "Credit held", "LAWMA owed to LAWMA", "Gateway transactions today", "Paystack Clearing balance", "Missed-payment checks switched off", "Move-outs awaiting landlord"]]]},
	{"doctype": "Workspace", "filters": [["name", "in", ["Estate", "Finance Office", "Estate Office"]]]},
	# Set in the desk (list-view columns; which roles open which report). Before every deploy, production's changes are
	# folded back into the fixtures (estate-erp gitops/scripts/config_diff.py), new records' names included here.
	{"doctype": "Property Setter", "filters": [["name", "in", ["Activity Log-communication_date-in_list_view", "Activity Log-full_name-in_list_view", "Activity Log-ip_address-in_list_view", "Activity Log-status-in_list_view", "Activity Log-subject-in_list_view", "Bank Account-account-in_list_view", "Bank Account-account_name-in_list_view", "Bank Account-bank_account_no-in_list_view", "Bank Account-company-in_list_view", "Bank Account-iban-in_list_view", "Estate Payment Gateway-account_name-in_list_view", "Estate Payment Gateway-enabled-in_list_view", "Estate Payment Gateway-environment-in_list_view", "Estate Payment Gateway-gateway_id-in_list_view", "Estate Payment Gateway-mock_mode-in_list_view", "Item-is_fixed_asset-in_list_view", "Item-is_sales_item-in_list_view", "Item-item_group-in_list_view", "Item-item_name-in_list_view", "Item-stock_uom-in_list_view", "Unit-building-in_list_view", "Unit-company-in_list_view", "Unit-occupant-in_list_view", "Unit-owner_customer-in_list_view", "Unit-status-in_list_view", "Unit-unit_name-in_list_view", "WhatsApp Template Status-category-in_list_view", "WhatsApp Template Status-last_checked-in_list_view", "WhatsApp Template Status-status-in_list_view", "WhatsApp Template Status-template_key-in_list_view", "WhatsApp Template Status-template_name-in_list_view"]]]},
	{"doctype": "Custom Role", "filters": [["name", "in", ["7c2kc21oh5", "7hbpja0iei", "7mjnalnh21", "818bdliebv", "86eo6922he", "8hj45qd1ad", "bn3mco09gv", "bn44rnr61b", "bn47gtb4p5", "bn47u0h7j1", "bn4bttobiq", "bn51jh09sm", "bn59p044f2", "jg93jopg2i", "ggr5v5e04j"]]]},
	# A report built in the desk that the President and the Managers use; edit it here, not in the desk.
	{"doctype": "Report", "filters": [["name", "in", ["Population Report"]]]},
	{
		"doctype": "Role",
		"filters": [
			[
				"name",
				"in",
				["Estate President", "Estate Administrator", "Finance Office", "Estate Office", "Security Gate", "Auditor"],
			]
		],
	},
	{
		"doctype": "Role Profile",
		"filters": [
			[
				"name",
				"in",
				["Estate President", "Estate Administrator", "Finance Office", "Estate Office", "Security Gate"],
			]
		],
	},
	{
		# Exported by *parent doctype*, not by role: once a doctype has ANY
		# Custom DocPerm row, Frappe ignores its standard DocPerm rows
		# entirely, so every doctype listed here carries a full copy of the
		# standard permissions as well as the estate roles' rows (see
		# docs/roles.md, "Custom DocPerm replaces standard permissions").
		"doctype": "Custom DocPerm",
		"filters": [
			[
				"parent",
				"in",
				[
					"Access Code",
					"Account",
					"Bank Account",
					"Bank Transaction",
					"Billing Run",
					"Block",
					"Building",
					"Company",
					"Contact",
					"Cost Center",
					"Customer",
					"Data Import",
					"Estate Notice",
					"Estate Settings",
					"Fiscal Year",
					"GL Entry",
					"Gate",
					"Gateway Transaction",
					"Infraction",
					"Infraction Type",
					"Issue",
					"Item",
					"Journal Entry",
					"Journal Entry Template",
					"LAWMA Defaulter",
					"Levy Run",
					"Mode of Payment",
					"Payment Entry",
					"Payment Ledger Entry",
					"Purchase Invoice",
					"Sales Invoice",
					"Staff Action Log",
					"Supplier",
					"Unit",
					"Unit Occupant",
					"Unit Suspension",
					"WhatsApp Template Status",
				],
			]
		],
	},
]

# ₦ amounts without kobo for whole naira, available in every portal/print template.
jinja = {"methods": ["estate_ops.utils.money.naira", "estate_ops.portal.credit_view.credit_line"]}

# The ESTAVO licence (spec 9): the hold pauses the estate's staff tools, first, before anything else answers; desk banner.
boot_session = "estate_ops.licensing.api.boot_session"
app_include_js = ["/assets/estate_ops/js/estavo_licence.js"]
before_request = ["estate_ops.master.before_request", "estate_ops.licensing.enforce.before_request", "estate_ops.portal.resident_site.before_request", "estate_ops.auditor.access_log.before_request", "estate_ops.portal.link_log.before_request", "estate_ops.access.guard_keys.before_request", "estate_ops.services.before_request"]
permission_query_conditions = {
	# the Rent module (spec 8.1 rules, plus: a renter's ID document is for the President and Administrator only)
	"Lease": "estate_ops.services.query_rentals",
	"Lease Change Log": "estate_ops.services.query_rentals",
	"Rent Schedule": "estate_ops.services.query_rentals",
	"Rent Handover": "estate_ops.services.query_rentals",
	"Rent Review": "estate_ops.services.query_rentals",
	"Renewal Offer": "estate_ops.services.query_rentals",
	"Quit Notice": "estate_ops.services.query_rentals",
	"Lease Move Out": "estate_ops.services.query_rentals",
	"Exit Certificate": "estate_ops.services.query_rentals",
	"Occupancy Snapshot": "estate_ops.services.query_rentals",
	"ISP Service Link": "estate_ops.services.query_isp_netavo",
	"ISP Hold": "estate_ops.services.query_isp_netavo",
	"ISP Outbox": "estate_ops.services.query_isp_netavo",
	"ISP Call Log": "estate_ops.services.query_isp_netavo",
	"ISP Event": "estate_ops.services.query_isp_netavo",
	"Renter Application": "estate_ops.services.query_rentals",
	"Renter ID File": "estate_ops.services.query_rentals",
	"Renter ID View": "estate_ops.services.query_rentals",
	"Building Payee Change": "estate_ops.services.query_rentals",
	"Lease Document": "estate_ops.rentals.leases.document_query",
	"Contact": "estate_ops.auditor.setup.contact_permission_query",
	"User": "estate_ops.auditor.setup.user_permission_query",
	"Role": "estate_ops.auditor.setup.role_permission_query",
	"Estate Notice": "estate_ops.announcements.service.permission_query",
	# Services & modules (spec 8.1): a switched-off service's records are not listed
	"Access Code": "estate_ops.services.query_access_codes",
	"Access Code Use": "estate_ops.services.query_access_codes",
	"Access Hold": "estate_ops.services.query_access_codes",
	"Gate": "estate_ops.services.query_access_codes",
	"Gate Exit Check": "estate_ops.services.query_access_codes",
	"Gate Guard": "estate_ops.services.query_access_codes",
	"Gate Guard Action Log": "estate_ops.services.query_access_codes",
	"Gate Key": "estate_ops.services.query_access_codes",
	"Gate Session": "estate_ops.services.query_access_codes",
	"Manual Gate Entry": "estate_ops.services.query_access_codes",
	"Infraction": "estate_ops.services.query_fines",
	"Infraction Evidence": "estate_ops.services.query_fines",
	"Infraction Type": "estate_ops.services.query_fines",
	"Move Out Request": "estate_ops.services.query_move_out",
	"Move Out Person": "estate_ops.services.query_move_out",
	"LAWMA Defaulter": "estate_ops.services.query_garbage_collection",
	"Levy Run": "estate_ops.services.query_levies",
	"Ownership Change Request": "estate_ops.services.query_ownership_change",
	"Ownership Change Owner": "estate_ops.services.query_ownership_change",
}
has_permission = {
	"Lease": "estate_ops.services.has_permission",
	"Lease Change Log": "estate_ops.services.has_permission",
	"Rent Schedule": "estate_ops.services.has_permission",
	"Rent Handover": "estate_ops.services.has_permission",
	"Rent Review": "estate_ops.services.has_permission",
	"Renewal Offer": "estate_ops.services.has_permission",
	"Quit Notice": "estate_ops.services.has_permission",
	"Lease Move Out": "estate_ops.services.has_permission",
	"Exit Certificate": "estate_ops.services.has_permission",
	"Occupancy Snapshot": "estate_ops.services.has_permission",
	"ISP Service Link": "estate_ops.services.has_permission",
	"ISP Hold": "estate_ops.services.has_permission",
	"ISP Outbox": "estate_ops.services.has_permission",
	"ISP Call Log": "estate_ops.services.has_permission",
	"ISP Event": "estate_ops.services.has_permission",
	"Renter Application": "estate_ops.services.has_permission",
	"Renter ID File": "estate_ops.services.has_permission",
	"Renter ID View": "estate_ops.services.has_permission",
	"Building Payee Change": "estate_ops.services.has_permission",
	"Lease Document": "estate_ops.rentals.leases.document_has_permission",
	"Contact": "estate_ops.auditor.setup.contact_has_permission",
	"User": "estate_ops.auditor.setup.user_has_permission",
	"Role": "estate_ops.auditor.setup.role_has_permission",
	"Estate Notice": "estate_ops.announcements.service.has_permission",
	# ... nor opened, created or changed
	"Access Code": "estate_ops.services.has_permission",
	"Access Code Use": "estate_ops.services.has_permission",
	"Access Hold": "estate_ops.services.has_permission",
	"Gate": "estate_ops.services.has_permission",
	"Gate Exit Check": "estate_ops.services.has_permission",
	"Gate Guard": "estate_ops.services.has_permission",
	"Gate Guard Action Log": "estate_ops.services.has_permission",
	"Gate Key": "estate_ops.services.has_permission",
	"Gate Session": "estate_ops.services.has_permission",
	"Manual Gate Entry": "estate_ops.services.has_permission",
	"Infraction": "estate_ops.services.has_permission",
	"Infraction Evidence": "estate_ops.services.has_permission",
	"Infraction Type": "estate_ops.services.has_permission",
	"Move Out Request": "estate_ops.services.has_permission",
	"Move Out Person": "estate_ops.services.has_permission",
	"LAWMA Defaulter": "estate_ops.services.has_permission",
	"Levy Run": "estate_ops.services.has_permission",
	"Ownership Change Request": "estate_ops.services.has_permission",
	"Ownership Change Owner": "estate_ops.services.has_permission",
}
on_login = ["estate_ops.master.on_login", "estate_ops.auditor.setup.on_login", "estate_ops.access.guard_keys.on_login"]
before_login = ["estate_ops.access.guard_keys.before_login"]
on_logout = ["estate_ops.access.guard_keys.on_logout"]
auth_hooks = ["estate_ops.auditor.setup.auth_hook", "estate_ops.master.auth_hook"]
update_website_context = ["estate_ops.portal.resident_site.update_website_context", "estate_ops.portal.brand.website_icons"]
