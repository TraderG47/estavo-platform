import frappe
from estate_ops.utils.money import naira

from estate_ops.access import household, service as access_service
from estate_ops.billing import transfers
from estate_ops.utils.account_status import get_customer_account_status
from estate_ops.portal import landlord, paylink
from estate_ops.portal.credit_view import credit_line
from estate_ops.whatsapp import audience as aud
from estate_ops.whatsapp import client
from estate_ops.whatsapp.contacts import owner_record
from estate_ops.whatsapp.auth_links import generate_login_link, generate_reset_link
from estate_ops.whatsapp.pdfs import get_receipt_pdf, get_statement_pdf
from estate_ops.whatsapp.ratelimit import check_rate_limit

UNREGISTERED_REPLY = "This number isn't registered, contact the estate office."
NOT_PORTAL_ENABLED_REPLY = "You're not set up for portal login yet — contact the estate office."
RATE_LIMITED_REPLY = "Too many login requests — please try again in a bit."

STATUS_MESSAGES = {
	"Active": "Your account is in good standing.",
	"Grace": "Your account has an overdue balance. Your estate services continue for now.",
	"Suspended": "Your account is on hold because bills are overdue: access codes are withdrawn and new ones can't be created. Paying what you owe in full restores your services. Reply PAY for how to pay.",
}


MENU_TTL_SECONDS = 7 * 86400


def visible_commands(contact, customer):
	"""The commands this sender may use, in menu order."""
	audience = aud.audience_for(contact, customer) or aud.PRIMARY
	out = []
	for cmd in COMMANDS:
		if audience not in cmd.get("audiences", PRIMARY_ONLY) and not _landlord_may(cmd, contact):
			continue
		eligible = cmd.get("eligible")
		if eligible and not eligible(contact, customer):
			continue
		out.append(cmd)
	return out


def _menu_key(contact, customer):
	return f"estate_ops:menu:{contact}:{customer}"


def _landlord_may(cmd, contact) -> bool:
	"""LOGIN and RESET for a landlord, resident or not, while the landlord portal is on."""
	return cmd["id"] in ("LOGIN", "RESET") and landlord.is_portal_landlord(contact)


def _portal_user(contact):
	if landlord.is_portal_landlord(contact):
		return landlord.ensure_login(contact)
	return frappe.db.get_value("Contact", contact, "user")


def numbered_menu(contact, customer):
	"""{number: command id}. HELP is always 0; the rest run 1, 2, 3... with no gaps,
	for exactly what this person can see."""
	menu = {}
	n = 0
	for cmd in visible_commands(contact, customer):
		if cmd["id"] == "HELP":
			menu["0"] = "HELP"
			continue
		n += 1
		menu[str(n)] = cmd["id"]
	return menu


def command_for_number(contact, customer, number):
	"""A number means what it meant in the menu this person was last shown."""
	shown = frappe.cache().get_value(_menu_key(contact, customer)) or numbered_menu(contact, customer)
	return _BY_ID.get(shown.get(number))


def handle_help(contact, customer, args):
	"""Lists only the commands this sender may actually use, numbered without gaps."""
	menu = numbered_menu(contact, customer)
	frappe.cache().set_value(_menu_key(contact, customer), menu, expires_in_sec=MENU_TTL_SECONDS)
	lines = ["Reply with any of these (number or word both work):"]
	for number, cid in menu.items():
		lines.append(f"{number}. {_BY_ID[cid]['label']}")
	return ["\n".join(lines)]


def _pay_now_link(contact, customer):
	"""A pay-only link (valid 7 days) for this account: it opens the pay page and nothing
	else. The rest of the portal still needs LOGIN."""
	return paylink.pay_url(customer)


def handle_balance(contact, customer, args):
	outstanding = (
		frappe.db.sql(
			"""
			select sum(outstanding_amount)
			from `tabSales Invoice`
			where customer = %s and docstatus = 1
			""",
			customer,
		)[0][0]
		or 0
	) + transfers.owed_by_journal(customer)
	lines = [f"Your outstanding balance is {naira(outstanding)}."]
	held = credit_line(customer)
	if held:
		lines.append(held + ".")
	lines.append(f"Pay now: {_pay_now_link(contact, customer)}")
	return ["\n".join(lines)]


def handle_status(contact, customer, args):
	from estate_ops.access.service import get_occupancy

	occ = get_occupancy(contact, customer)
	result = get_customer_account_status(customer, occ.unit if occ else None)
	lines = [STATUS_MESSAGES[result["status"]]]
	held = credit_line(customer)
	if held:
		lines.append(held + ".")
	if result["owed"]:
		lines.append(
			f"Months owed ({result['months_owed']}): "
			+ ", ".join(f"{e['month']} {naira(e['amount'])}" for e in result["owed"])
			+ f". Total {naira(result['total_owed'])}."
		)
		if result["suspends_on"]:
			lines.append(f"Services will be withdrawn on {result['suspends_on'].strftime('%-d %B %Y')} if this stays unpaid.")
	return ["\n".join(lines)]


def handle_statement(contact, customer, args):
	result = get_statement_pdf(customer)
	return [("pdf", result[0], result[1], "Statement of account - last 3 months")]


def handle_receipt(contact, customer, args):
	result = get_receipt_pdf(customer)
	if not result:
		return ["No payments on file yet."]
	pdf_bytes, filename = result
	return [("pdf", pdf_bytes, filename, "Your most recent payment receipt")]


def handle_pay(contact, customer, args):
	outstanding = (
		frappe.db.sql(
			"""
			select sum(outstanding_amount)
			from `tabSales Invoice`
			where customer = %s and docstatus = 1
			""",
			customer,
		)[0][0]
		or 0
	) + transfers.owed_by_journal(customer)
	amount_line = f"Amount due: {naira(outstanding)}."
	pay_link_line = f"Pay online: {_pay_now_link(contact, customer)}"
	held = credit_line(customer)
	if held:
		amount_line += f" {held}."

	account_number, bank, account_name = frappe.db.get_value(
		"Customer",
		customer,
		["virtual_account_number", "virtual_account_bank", "virtual_account_name"],
	)
	if account_number:
		return [
			"\n".join(
				[
					"Pay to:",
					f"Account Name: {account_name}",
					f"Account Number: {account_number}",
					f"Bank: {bank}",
					amount_line,
					pay_link_line,
				]
			)
		]

	# No virtual account set up yet — fall back to the estate's own bank
	# account via its Company. Design note: once Squad DVA creation + its
	# payment webhook exist, they populate the fields above and this
	# fallback simply stops being used — no change needed here.
	company = _get_customer_company(customer)
	bank_account = (
		frappe.db.get_value(
			"Bank Account",
			{"company": company, "is_company_account": 1},
			"name",
			order_by="is_default desc",
		)
		if company
		else None
	)
	if bank_account:
		bank_account_no, bank_name = frappe.db.get_value(
			"Bank Account", bank_account, ["bank_account_no", "bank"]
		)
		return [
			"\n".join(
				[
					"Pay to the estate account:",
					f"Account Number: {bank_account_no}",
					f"Bank: {bank_name}",
					f"Use your Customer ID ({customer}) as the payment reference.",
					amount_line,
					pay_link_line,
				]
			)
		]

	return [
		"\n".join(
			[
				"Payment details aren't set up yet — please contact the estate office.",
				amount_line,
				pay_link_line,
			]
		)
	]


def handle_report(contact, customer, args):
	description = args.strip()
	if not description:
		return ["Please describe the issue, e.g. REPORT Water leak in bathroom"]

	subject = description[:60]
	if aud.audience_for(contact, customer) == aud.LANDLORD:
		building = frappe.db.get_value("Building", {"owner_contact": contact}, "name") or ", ".join(getattr(owner_record(contact), "units", []))
		subject = f"Property issue ({building}): {description}"[:140]
		description = f"Reported by the property owner for building {building}.\n\n{description}"
	issue = create_issue(customer, contact, subject, description, via="WhatsApp")
	return [f"Your report {issue.name} has been logged."]


def handle_login(contact, customer, args):
	user = _portal_user(contact)
	if not user:
		return [NOT_PORTAL_ENABLED_REPLY]
	if not check_rate_limit(f"login:{contact}"):
		return [RATE_LIMITED_REPLY]
	link, expiry = generate_login_link(user)
	return [f"Tap to log in (expires in {expiry} minutes, one-time use):\n{link}"]


def handle_reset(contact, customer, args):
	user = _portal_user(contact)
	if not user:
		return [NOT_PORTAL_ENABLED_REPLY]
	if not check_rate_limit(f"reset:{contact}"):
		return [RATE_LIMITED_REPLY]
	link = generate_reset_link(user)
	return [f"Set or reset your password here (one-time use):\n{link}"]


def handle_code(contact, customer, args):
	return [household.request_standard_code(contact, customer, args)]


def handle_special(contact, customer, args):
	return [household.request_special_code(contact, customer, args)]


def handle_codes(contact, customer, args):
	first, _, rest = (args or "").strip().partition(" ")
	if first.upper() == "REPORT":
		return [household.request_codes_report(contact, customer, rest)]
	return [household.list_active_codes(contact, customer)]


def handle_users(contact, customer, args):
	return [household.list_members(contact, customer)]


def handle_codes_report(contact, customer, args):
	return [household.request_codes_report(contact, customer, args)]


def handle_add(contact, customer, args):
	return [household.add_requester(contact, customer, args)]


def handle_deputy(contact, customer, args):
	return [household.deputy_command(contact, customer, args)]


def handle_remove(contact, customer, args):
	return [household.remove_requester(contact, customer, args)]


def create_issue(customer, contact, subject, description, via, category=None):
	"""The one way an Issue is raised (WhatsApp REPORT and the portal both come here).

	ERPNext clears `customer` on an Issue saved by a Guest or website user (it treats it as a
	staff-only field), and WhatsApp runs as Guest, so the Customer is set again after the
	insert. Without that the portal could not find the household's issues."""
	issue = frappe.get_doc(
		{
			"doctype": "Issue", "customer": customer, "contact": contact, "subject": subject[:140],
			"description": description, "priority": "Medium", "estate_category": category, "raised_via": via,
		}
	).insert(ignore_permissions=True)
	frappe.db.set_value("Issue", issue.name, "customer", customer, update_modified=False)
	issue.customer = customer
	_notify_support_team(issue)
	return issue


def _notify_support_team(issue):
	support_email = frappe.conf.get("estate_ops_support_email")
	if not support_email:
		return
	via = f" (raised via {issue.get('raised_via')})" if issue.get("raised_via") else ""
	frappe.sendmail(
		recipients=[support_email],
		subject=f"New resident report: {issue.name}{via}",
		message=f"<p>{frappe.utils.escape_html(issue.description)}</p><p>Customer: {issue.customer}</p><p>Raised via: {issue.get('raised_via') or ''}</p>",
	)


def _get_customer_company(customer):
	return frappe.db.get_value(
		"Unit",
		{"owner_customer": customer},
		"company",
	) or frappe.db.get_value(
		"Unit",
		{"occupant": customer},
		"company",
	)


PRIMARY_ONLY = {aud.PRIMARY}
PRIMARY_AND_MEMBERS = {aud.PRIMARY, aud.MEMBER}
EVERYONE = {aud.PRIMARY, aud.MEMBER, aud.LANDLORD}
BILLING_AUDIENCES = {aud.PRIMARY, aud.LANDLORD}

COMMANDS = [
	{"keys": ["HELP"], "label": "HELP - show this list", "handler": handle_help, "audiences": EVERYONE},
	{"keys": ["BALANCE"], "label": "BALANCE - your outstanding balance", "handler": handle_balance, "audiences": BILLING_AUDIENCES, "area": "billing"},
	{"keys": ["STATUS"], "label": "STATUS - your account status", "handler": handle_status, "audiences": PRIMARY_ONLY, "area": "billing"},
	{"keys": ["STATEMENT"], "label": "STATEMENT - statement of account (last 3 months, PDF)", "handler": handle_statement, "audiences": BILLING_AUDIENCES, "area": "billing"},
	{"keys": ["RECEIPT"], "label": "RECEIPT - your most recent payment receipt (PDF)", "handler": handle_receipt, "audiences": BILLING_AUDIENCES, "area": "billing"},
	{"keys": ["PAY"], "label": "PAY - how to pay", "handler": handle_pay, "audiences": BILLING_AUDIENCES, "area": "billing"},
	{"keys": ["REPORT"], "label": "REPORT <description> - log a maintenance/issue report", "handler": handle_report, "audiences": {aud.PRIMARY, aud.LANDLORD}, "area": "issues"},
	{"keys": ["LOGIN"], "label": "LOGIN - get a one-time portal login link", "handler": handle_login, "audiences": PRIMARY_ONLY, "area": "portal"},
	{"keys": ["RESET"], "label": "RESET - set or reset your portal password", "handler": handle_reset, "audiences": PRIMARY_ONLY, "area": "portal"},
	# Phase 3 (access codes + household authorisation). `eligible` hides a
	# command from HELP for senders who couldn't use it; the handlers still
	# refuse politely if an ineligible sender types it anyway.
	{"keys": ["CODE"], "label": "CODE <visitor> [15m|20m|1h|6h|1d] - visitor access code (single use, default 1h)", "handler": handle_code, "eligible": access_service.is_standard_eligible, "audiences": PRIMARY_AND_MEMBERS},
	{"keys": ["SPECIAL"], "label": "SPECIAL <visitor> <uses 1-12> <validity e.g. 3d> - reusable access code", "handler": handle_special, "eligible": access_service.is_special_eligible, "audiences": PRIMARY_AND_MEMBERS},
	{"keys": ["CODES"], "label": "CODES - your active access codes, time left and uses remaining", "handler": handle_codes, "eligible": access_service.is_standard_eligible, "audiences": PRIMARY_AND_MEMBERS},
	{"keys": ["ADD"], "label": "ADD <phone> <name> - authorise someone in your household to request codes", "handler": handle_add, "eligible": access_service.is_primary_eligible, "audiences": PRIMARY_ONLY, "area": "household"},
	{"keys": ["REMOVE"], "label": "REMOVE <number> - remove someone from your household (number from USERS; you will be asked to confirm)", "handler": handle_remove, "eligible": access_service.is_primary_eligible, "audiences": PRIMARY_ONLY, "area": "household"},
	{"id": "CODES_REPORT", "keys": ["CODES REPORT"], "label": "CODES REPORT <1w|2w|3w|4w> - PDF history of access codes (default 1w)", "handler": handle_codes_report, "eligible": access_service.is_standard_eligible, "audiences": PRIMARY_AND_MEMBERS},
	{"keys": ["DEPUTY"], "label": "DEPUTY <member number or phone> - appoint a deputy (DEPUTY REMOVE to end it; you will be asked to confirm)", "handler": handle_deputy, "eligible": access_service.is_primary_only_eligible, "audiences": PRIMARY_ONLY, "area": "deputy"},
	{"keys": ["LIST", "USERS"], "label": "USERS - who is in your household (the primary occupant sees everyone)", "handler": handle_users, "eligible": lambda contact, customer: access_service.get_occupancy(contact, customer) is not None, "audiences": PRIMARY_ONLY, "area": "household"},
]

for _cmd in COMMANDS:
	_cmd.setdefault("id", _cmd["keys"][-1])
_KEY_TO_COMMAND = {key.upper(): cmd for cmd in COMMANDS for key in cmd["keys"]}
_BY_ID = {cmd["id"]: cmd for cmd in COMMANDS}


NO_OWNER_ACCOUNT = "Nothing is billed to you as an owner at the moment."


def dispatch(contact: str, customer: str, message_body: str):
	"""Returns (matched_command_label_or_None, reply_parts list).

	reply_parts is a list where each item is either a plain string (send as
	a text message) or a ("pdf", bytes, filename, caption) tuple (send as a
	document).

	Menus depend on who the sender is (whatsapp/audience.py): the Primary
	Resident gets everything for their unit; Household/Staff members a
	restricted menu; a non-resident landlord only owner-billed account
	commands and REPORT. A numbered reply is mapped to its command first, so
	numbers obey exactly the same rules as typed words.
	"""
	first_word, _, rest = message_body.strip().partition(" ")
	audience = aud.audience_for(contact, customer)
	if audience is None:
		return None, [UNREGISTERED_REPLY]

	if first_word.upper() in ("YES", "NO") and not rest and audience == aud.PRIMARY:
		# Answer to a pending "Remove <name>? Reply YES to confirm" prompt. With
		# nothing pending it falls through and is just an unknown command.
		answer = household.handle_confirmation(contact, customer, first_word)
		if answer is not None:
			return "REMOVE " + first_word.upper(), [answer]

	if first_word.isdigit():
		command = command_for_number(contact, customer, first_word)
	else:
		command = _KEY_TO_COMMAND.get(first_word.upper())
	if not command:
		if audience == aud.LANDLORD:
			return None, [aud.LANDLORD_DECLINE]
		if audience == aud.MEMBER:
			return None, handle_help(contact, customer, "")  # their own, restricted menu
		return None, ["Unknown command. Reply HELP to see what I can do."]

	label = command["id"]
	if audience == aud.LANDLORD and not customer and command.get("area") == "billing":
		return label, [NO_OWNER_ACCOUNT]  # an owner on record with nothing billed to them yet
	if audience not in command.get("audiences", PRIMARY_ONLY) and not _landlord_may(command, contact):
		return label, [aud.decline_message(audience, command.get("area", "household"), contact, customer)]

	reply_parts = command["handler"](contact, customer, rest)
	return label, reply_parts


def send_reply(to: str, reply_parts, sent: list | None = None) -> list:
	"""Send each part; returns the message id (wamid) Meta gave each one, so its delivery status can be matched later.
	`sent`, when given, collects what each part went out as: (type, text shown), for the message log."""
	from estate_ops.whatsapp.delivery import message_id_of

	ids, sent = [], [] if sent is None else sent
	for part in reply_parts:
		if getattr(part, "png", None):  # a CodeReply: one picture, its caption the text
			try:
				response = client.send_image(to, part.png(), part.caption, reply=True)
				sent.append(("Image", part.caption))
				ids.append(message_id_of(response if isinstance(response, dict) else None))
				continue
			except Exception:  # a failed picture never stops a code being delivered
				frappe.log_error(title="QR not sent; the plain text reply goes instead", message=frappe.get_traceback())
		if isinstance(part, tuple) and part[0] == "pdf":
			_, pdf_bytes, filename, caption = part
			response = client.send_pdf(to, pdf_bytes, filename, caption=caption, reply=True)
			sent.append(("Document", f"[PDF: {caption}]"))
		elif getattr(part, "buttons", None):  # a ButtonPrompt: interactive message with YES / NO buttons
			response = client.send_interactive_buttons(to, str(part), list(part.buttons), footer=getattr(part, "footer", None), reply=True)
			sent.append(("Buttons", str(part)))
		else:
			response = client.send_text_message(to, str(part), reply=True)
			sent.append(("Text", str(part)))
		ids.append(message_id_of(response if isinstance(response, dict) else None))
	return ids
