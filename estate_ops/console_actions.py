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
}
