"""Outgoing e-mail for a site from one credentials file, run through `ops/mail.py`; nothing secret is ever returned or printed.

The provider is plain configuration (Google Workspace's SMTP relay today). The file (`~/estavo-stack/secrets/sites/smtp.env` on the host,
`/run/estavo-secrets/smtp.env` in the backend, mode 600) holds one NAME=value per line:

    SMTP_HOST=smtp-relay.gmail.com        (default)
    SMTP_PORT=587                         (default; 587 is STARTTLS, 465 is SSL)
    SMTP_LOGIN=<the Workspace user>
    SMTP_KEY=<its app password>
    MAIL_FROM_ALERTS=alerts@flexsourceltd.com      platform alerts: licence, break-glass, payments that need a look
    MAIL_FROM_BILLING=billing@flexsourceltd.com    credit and billing: top-up requests, unit notices, statements, invoices
    MAIL_FROM_NOREPLY=noreply@flexsourceltd.com    everything else, residents included (the site's default sender)
    # optional, to send one role through another provider later (e.g. residents through a bulk sender); any of the four, per role:
    MAIL_NOREPLY_HOST=...   MAIL_NOREPLY_PORT=...   MAIL_NOREPLY_LOGIN=...   MAIL_NOREPLY_KEY=...

Each role becomes an Email Account of the site (Frappe keeps the key encrypted in the site's own database). `frappe.sendmail(sender=...)`
picks the account whose address matches; mail with no sender goes through the default account, the noreply role. Moving a role to another
provider is an edit of this file and `ops/mail.py apply`: no code changes."""

import frappe

DEFAULT_PATH = "/run/estavo-secrets/smtp.env"
DEFAULT_HOST, DEFAULT_PORT = "smtp-relay.gmail.com", 587
ROLES = {"alerts": "ESTAVO Alerts", "billing": "ESTAVO Billing", "noreply": "ESTAVO Noreply"}  # role -> the Email Account's name
DEFAULT_ROLE = "noreply"
# The name people see on the platform's own mail; resident and renter mail (the default role) shows "<Estate name> via ESTAVO" instead (branding).
DISPLAY = {"alerts": "ESTAVO Alerts", "billing": "Flexsource Billing"}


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


def _port(value, name: str) -> int:
	try:
		return int(value)
	except (TypeError, ValueError):
		frappe.throw(f"{name} must be a number (587 for the Google relay).")


def settings(cfg: dict) -> dict:
	"""{role: {address, host, port, login, key}}: each role's provider is the shared one unless MAIL_<ROLE>_* names its own."""
	out, problems = {}, []
	for role in ROLES:
		up = role.upper()
		address = cfg.get(f"MAIL_FROM_{up}", "")
		if "@" not in address:
			problems.append(f"MAIL_FROM_{up}")
		login = cfg.get(f"MAIL_{up}_LOGIN") or cfg.get("SMTP_LOGIN")
		key = cfg.get(f"MAIL_{up}_KEY") or cfg.get("SMTP_KEY")
		if not login:
			problems.append("SMTP_LOGIN")
		if not key:
			problems.append("SMTP_KEY")
		out[role] = {"address": address, "login": login, "key": key,
		             "host": cfg.get(f"MAIL_{up}_HOST") or cfg.get("SMTP_HOST") or DEFAULT_HOST,
		             "port": _port(cfg.get(f"MAIL_{up}_PORT") or cfg.get("SMTP_PORT") or DEFAULT_PORT, f"the {role} port")}
	if problems:
		frappe.throw("The mail credentials file lacks or mistypes: " + ", ".join(sorted(set(problems))) + " (the names, never the values, are listed).")
	return out


def read(path: str = DEFAULT_PATH) -> dict:
	try:
		with open(path) as f:
			cfg = parse_env(f.read())
	except OSError:
		frappe.throw(f"The mail credentials file {path} is missing or unreadable.")
	return settings(cfg)


def apply(path: str = DEFAULT_PATH, verify: int = 1) -> dict:
	"""Create or update this site's three outgoing Email Accounts from the file; the noreply one is the default. Frappe checks each SMTP
	login when it saves. Returns the addresses and servers, never a login or a key."""
	roles = read(path)
	done = {}
	for role, s in roles.items():
		name = ROLES[role]
		existing = frappe.db.exists("Email Account", name)
		doc = frappe.get_doc("Email Account", name) if existing else frappe.new_doc("Email Account")
		doc.update({
			"email_account_name": name, "email_id": s["address"], "enable_outgoing": 1, "default_outgoing": 1 if role == DEFAULT_ROLE else 0,
			"enable_incoming": 0, "smtp_server": s["host"], "smtp_port": s["port"], "use_tls": 1 if s["port"] != 465 else 0,
			"use_ssl": 1 if s["port"] == 465 else 0, "login_id_is_different": 1, "login_id": s["login"], "password": s["key"],
			"awaiting_password": 0, "always_use_account_email_id_as_sender": 1, "no_smtp_authentication": 0,
		})
		if not verify:
			doc.flags.ignore_validate = True
		doc.save(ignore_permissions=True) if existing else doc.insert(ignore_permissions=True)
		done[role] = {"from": s["address"], "server": s["host"], "port": s["port"]}
	frappe.db.commit()
	return {"site": frappe.local.site, "accounts": done}


def sender(role: str) -> str | None:
	"""The address of a role's Email Account on this site, for `frappe.sendmail(sender=...)`; None where mail is not set up (the site's default
	account, or none, is then used as before)."""
	if role not in ROLES:
		return None
	return frappe.db.get_value("Email Account", {"email_account_name": ROLES[role], "enable_outgoing": 1}, "email_id") or None


def send_test(to: str, role: str = DEFAULT_ROLE) -> dict:
	"""One test message from a role, sent at once. The answer says whether the mail server accepted it, never why in detail."""
	if "@" not in (to or ""):
		frappe.throw("Give an e-mail address.")
	if role not in ROLES:
		frappe.throw(f"The role is one of {', '.join(ROLES)}.")
	try:
		frappe.sendmail(recipients=[to], sender=sender(role), subject=f"ESTAVO test e-mail ({role}) from {frappe.local.site}",
		                message=f"This is a test from the {role} sender. If you can read it, outgoing e-mail works from this site.", now=True)
	except Exception as e:
		return {"site": frappe.local.site, "role": role, "sent": False, "error": type(e).__name__}
	return {"site": frappe.local.site, "role": role, "sent": True, "from": sender(role)}
