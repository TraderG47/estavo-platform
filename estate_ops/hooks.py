app_name = "estate_ops"
app_title = "Estate Ops"
app_publisher = "Kingsbay Estate"
app_description = "WhatsApp resident commands for Kingsbay Estate operations"
app_email = "admin@kingsbayestate.com.ng"
app_license = "mit"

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
					"Customer-estate_status_override",
					"Customer-estate_status_override_reason",
					"Customer-virtual_account_number",
					"Customer-virtual_account_bank",
					"Customer-virtual_account_name",
				],
			]
		],
	}
]
