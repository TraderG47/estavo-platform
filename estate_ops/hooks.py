app_name = "estate_ops"
app_title = "Estate Ops"
app_publisher = "Kingsbay Estate"
app_description = "WhatsApp resident commands for Kingsbay Estate operations"
app_email = "admin@kingsbayestate.com.ng"
app_license = "mit"

after_install = "estate_ops.install.after_install"

doc_events = {
	"User": {
		"after_insert": "estate_ops.portal.user_scoping.apply_company_user_permission",
		"on_update": "estate_ops.portal.user_scoping.apply_company_user_permission",
	}
}

fixtures = [
	{
		"doctype": "Custom Field",
		"filters": [
			[
				"name",
				"in",
				[
					"Company-access_code_requester_limit",
					"Company-grace_period_days",
					"Company-resident_email_domain",
					"Customer-estate_status_override",
					"Customer-estate_status_override_reason",
					"Customer-virtual_account_number",
					"Customer-virtual_account_bank",
					"Customer-virtual_account_name",
					"Customer-moved_out",
					"Subscription-unit",
					"User-estate_company",
					"User-is_placeholder_email",
				],
			]
		],
	},
	{
		"doctype": "Role",
		"filters": [
			[
				"name",
				"in",
				["Estate Manager", "Estate Accountant", "Estate Office", "Security Gate"],
			]
		],
	},
	{
		"doctype": "Role Profile",
		"filters": [
			[
				"name",
				"in",
				["Estate Manager", "Estate Accountant", "Estate Office", "Security Gate"],
			]
		],
	},
	{
		"doctype": "Custom DocPerm",
		"filters": [
			[
				"role",
				"in",
				["Estate Manager", "Estate Accountant", "Estate Office", "Security Gate"],
			]
		],
	},
]
