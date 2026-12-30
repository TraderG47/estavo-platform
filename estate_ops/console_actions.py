"""The forms of the console's actions (console v2): what each action asks for, in the operator's words. No Frappe here, so the ops tests can check these
against the runner's allow-list (ops/runner.py ACTIONS): the two must name the same actions and the same arguments."""

SETTING_KEYS = ("vat_registered", "prices_include_vat", "vat_rate", "flexsource_tax_id", "bank_name", "bank_account_name", "bank_account_number",
                "wa_rate_utility", "wa_rate_authentication", "wa_rate_marketing", "wa_rate_service", "usd_ngn_rate")

FORMS = {
	"platform_settings": {"title": "Show the platform settings", "fields": []},
	"platform_setting": {"title": "Change a platform setting", "fields": [
		{"name": "key", "label": "Setting", "kind": "select", "options": list(SETTING_KEYS),
		 "help": "wa_rate_* are Meta's prices in US dollars per message; usd_ngn_rate is naira per dollar (the rate the bank actually charged on Meta's last payment)"},
		{"name": "value", "label": "Value", "kind": "text"},
		{"name": "reason", "label": "Why", "kind": "text"},
		{"name": "effective", "label": "Effective from (optional)", "kind": "date", "help": "left empty: the 1st of next month (today for a setting's first value)"}]},
	"backup_run": {"title": "Back up now", "fields": [{"name": "name", "label": "Client, console or hooks", "kind": "text", "help": "a client's id, or console, or hooks"}]},
	"wa_usage": {"title": "A client's WhatsApp usage for a month (posts nothing)", "fields": [
		{"name": "tenant", "label": "Client id", "kind": "text"}, {"name": "period", "label": "Month", "kind": "text", "help": "YYYY-MM"}]},
	"alert_ack": {"title": "Acknowledge a payment alert", "fields": [
		{"name": "number", "label": "Alert number", "kind": "number"}, {"name": "note", "label": "What you did", "kind": "text"}]},
	"staff_2fa_reset": {"title": "Reset a staff member's two-factor", "needs_code": True, "fields": [
		{"name": "tenant", "label": "Client id", "kind": "text"}, {"name": "email", "label": "Their e-mail", "kind": "text"},
		{"name": "reason", "label": "Who asked and how you identified them", "kind": "text",
		 "help": "only after calling the person back on the number on file; for an Estate President, also a second estate officer (A11)"}]},
	"licence_show": {"title": "Show a client's licence", "fields": [{"name": "tenant", "label": "Client id", "kind": "text"}]},
	"licence_issue": {"title": "Issue a licence", "fields": [
		{"name": "tenant", "label": "Client id", "kind": "text"},
		{"name": "kind", "label": "Kind", "kind": "select", "options": ["demo", "term", "perpetual", "flow", "annual", "perpetual_plan"], "help": "demo: 1 to 3 months; term: 1 to 5 years; flow, annual and perpetual_plan are the priced plans"},
		{"name": "period", "label": "Months (demo) or years (term)", "kind": "number"},
		{"name": "units", "label": "Licensed units (plans)", "kind": "number"},
		{"name": "terms", "label": "Plan terms", "kind": "text", "help": "like unit_price=500,sweep_cap_percent=10; a real client's price terms must all be given, and none a placeholder"},
		{"name": "grace_weeks", "label": "Grace weeks (optional)", "kind": "number"},
		{"name": "confirm_text", "label": "For a real client, type the words", "kind": "text", "help": "<client id> <kind> <period or none>, exactly: it is your confirmation that you name the client, the kind and the period"}]},
	"licence_renew": {"title": "Renew a licence", "fields": [
		{"name": "tenant", "label": "Client id", "kind": "text"}, {"name": "years", "label": "Years (1 to 5)", "kind": "number"}, {"name": "grace_weeks", "label": "Grace weeks (optional)", "kind": "number"},
		{"name": "confirm_text", "label": "For a real client, type the words", "kind": "text", "help": "<client id> renew <years>, exactly"}]},
	"paystack_environment": {"title": "Payments: test or live", "fields": [
		{"name": "tenant", "label": "Client id", "kind": "text"}, {"name": "environment", "label": "Environment", "kind": "select", "options": ["test", "live"]},
		{"name": "confirm_text", "label": "To go live, type the words", "kind": "text", "help": "LIVE <client id>. Only after the Paystack KYC and when you have named the client; the command refuses a client with no live subaccount"}]},
	"whatsapp_assign": {"title": "Assign a WhatsApp number", "fields": [
		{"name": "tenant", "label": "Client id", "kind": "text"}, {"name": "phone_number_id", "label": "Meta phone number id", "kind": "text"}, {"name": "phone_number", "label": "The number", "kind": "text", "help": "with its country code, like +2347000000000"},
		{"name": "waba", "label": "Whose WABA", "kind": "select", "options": ["flexsource", "estate"]}, {"name": "waba_id", "label": "WABA id (optional)", "kind": "text"},
		{"name": "kind", "label": "What kind of number", "kind": "select", "options": ["customer", "test_number", "staging_real_number", "reassign"], "help": "reassign: a number another client released"},
		{"name": "reason", "label": "Why", "kind": "text"}]},
	"whatsapp_release": {"title": "Release a WhatsApp number", "fields": [{"name": "tenant", "label": "Client id", "kind": "text"}, {"name": "reason", "label": "Why", "kind": "text"}]},
	"whatsapp_transfer": {"title": "Move a WhatsApp number to another client", "fields": [
		{"name": "tenant", "label": "From (client id)", "kind": "text"}, {"name": "to", "label": "To (client id)", "kind": "text"}, {"name": "reason", "label": "Why", "kind": "text"}]},
	"features_show": {"title": "Show a client's entitlements", "fields": [{"name": "tenant", "label": "Client id", "kind": "text"}]},
	"features_change": {"title": "Grant or revoke features", "fields": [
		{"name": "tenant", "label": "Client id", "kind": "text"}, {"name": "change", "label": "Change", "kind": "select", "options": ["grant", "revoke"]},
		{"name": "keys", "label": "Features", "kind": "text", "help": "feature keys separated by commas (ops/features.py list)"},
		{"name": "confirm_text", "label": "For a real client, type the words", "kind": "text", "help": "<client id> grant (or revoke), exactly"}]},
	"new_client": {"title": "New client", "fields": [
		{"name": "id", "label": "Client id", "kind": "text", "help": "lower-case letters, digits and hyphens"}, {"name": "name", "label": "Company name", "kind": "text"},
		{"name": "code", "label": "Payment prefix", "kind": "text", "help": "3 or 4 capital letters, starting like the company name"},
		{"name": "type", "label": "Type", "kind": "select", "options": ["estate", "rental"]}, {"name": "site", "label": "Site name", "kind": "text", "help": "like client.flexsourceltd.com"}]},
}
