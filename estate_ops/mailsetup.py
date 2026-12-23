"""Outgoing e-mail for a site from one credentials file (Brevo SMTP), run through `ops/mail.py`; nothing secret is ever returned or printed.

The file (`~/estavo-stack/secrets/sites/smtp.env` on the host, `/run/estavo-secrets/smtp.env` in the backend, mode 600) holds one
NAME=value per line: SMTP_HOST, SMTP_PORT, SMTP_LOGIN, SMTP_KEY, SMTP_FROM. Frappe keeps the key encrypted in the site's own
database, in a default outgoing Email Account named "ESTAVO Mail"."""

import frappe

DEFAULT_PATH = "/run/estavo-secrets/smtp.env"
KEYS = ("SMTP_HOST", "SMTP_PORT", "SMTP_LOGIN", "SMTP_KEY", "SMTP_FROM")
ACCOUNT = "ESTAVO Mail"


def parse_env(text: str) -> dict:
	"""NAME=value lines; blank lines and # comments are ignored; one pair of surrounding quotes is removed."""
	out = {}
	for line in (text or "").splitlines():
		line = line.strip()
		if not line or line.startswith("#") or "=" not in line:
			continue
		name, _, value = line.partition("=")
		value = value.strip()
		if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
			value = value[1:-1]
		out[name.strip().removeprefix("export ").strip()] = value
	return out


def read(path: str = DEFAULT_PATH) -> dict:
	try:
		with open(path) as f:
			cfg = parse_env(f.read())
	except OSError:
		frappe.throw(f"The mail credentials file {path} is missing or unreadable.")
	missing = [k for k in KEYS if not cfg.get(k)]
	if missing:
		frappe.throw("The mail credentials file lacks: " + ", ".join(missing) + " (the names, never the values, are listed).")
	try:
		cfg["port"] = int(cfg["SMTP_PORT"])
	except ValueError:
		frappe.throw("SMTP_PORT must be a number (587 for Brevo).")
	if "@" not in cfg["SMTP_FROM"]:
		frappe.throw("SMTP_FROM must be an e-mail address.")
	return cfg


def apply(path: str = DEFAULT_PATH, verify: int = 1) -> dict:
	"""Create or update this site's default outgoing Email Account from the file. Frappe checks the SMTP login when it saves."""
	cfg = read(path)
	existing = frappe.db.exists("Email Account", ACCOUNT)
	doc = frappe.get_doc("Email Account", ACCOUNT) if existing else frappe.new_doc("Email Account")
	doc.update({
		"email_account_name": ACCOUNT, "email_id": cfg["SMTP_FROM"], "enable_outgoing": 1, "default_outgoing": 1, "enable_incoming": 0,
		"smtp_server": cfg["SMTP_HOST"], "smtp_port": cfg["port"], "use_tls": 1 if cfg["port"] != 465 else 0, "use_ssl": 1 if cfg["port"] == 465 else 0,
		"login_id_is_different": 1, "login_id": cfg["SMTP_LOGIN"], "password": cfg["SMTP_KEY"], "awaiting_password": 0,
		"always_use_account_email_id_as_sender": 1, "no_smtp_authentication": 0,
	})
	if not verify:
		doc.flags.ignore_validate = True
	doc.save(ignore_permissions=True) if existing else doc.insert(ignore_permissions=True)
	frappe.db.commit()
	return {"site": frappe.local.site, "account": ACCOUNT, "server": cfg["SMTP_HOST"], "port": cfg["port"], "from": cfg["SMTP_FROM"]}


def send_test(to: str) -> dict:
	"""One test message, sent at once. The answer says whether the mail server accepted it, never why in detail."""
	if "@" not in (to or ""):
		frappe.throw("Give an e-mail address.")
	try:
		frappe.sendmail(recipients=[to], subject=f"ESTAVO test e-mail from {frappe.local.site}",
		                message="This is a test. If you can read it, outgoing e-mail works from this site (alerts, licence credit requests).", now=True)
	except Exception as e:
		return {"site": frappe.local.site, "sent": False, "error": type(e).__name__}
	return {"site": frappe.local.site, "sent": True}
