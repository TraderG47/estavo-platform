"""When an estate's notifications are switched ON for the first time, each household gets ONE "your current balance" message (e-mail, and WhatsApp once Meta has approved a template for it, Q12), with the Pay link,
instead of the invoice e-mails that were held while the switch was off (Q67, accepted 31 Dec). It is never sent twice for a household (the log is the memory), and never by switching off and on again.
A household with nothing owed is told so: the message says where the account stands, whatever it is."""
import frappe
from frappe import _
from frappe.utils import escape_html

KEY = "current_balance"


def owed(customer) -> float:
	from estate_ops.billing import transfers

	return float(frappe.db.sql("select sum(outstanding_amount) from `tabSales Invoice` where customer = %s and docstatus = 1", customer)[0][0] or 0) + float(transfers.owed_by_journal(customer) or 0)


def households(company) -> list:
	"""[customer] with an active Primary Resident in a unit of the company, once each."""
	rows = frappe.db.sql("""select distinct uo.customer from `tabUnit Occupant` uo join `tabUnit` u on u.name = uo.parent
		where uo.parenttype = 'Unit' and uo.is_primary = 1 and ifnull(uo.customer, '') != '' and uo.active_to is null and u.company = %s order by uo.customer""", company)
	return [r[0] for r in rows]


def send_all(company: str) -> dict:
	from estate_ops.portal import paylink
	from estate_ops.utils.money import naira
	from estate_ops.whatsapp import notify

	out = {"households": 0, "sent": 0}
	for customer in households(company):
		amount = owed(customer)
		url = paylink.pay_url(customer) if amount > 0 else ""
		text = f"Your current balance is {naira(amount)}." if amount > 0 else "Your account is up to date: you owe nothing."
		body = f"<p>{escape_html(text)}</p>" + (f'<p><a href="{escape_html(url)}">Pay now</a></p>' if url else "")
		out["households"] += 1
		for contact, co in notify.billing_recipients(customer):
			res = notify.send(KEY, co or company, contact, [], auto=False, subject=_("Your current balance"), email_body=body, reference=("Customer", customer), dedupe_days=3650)
			out["sent"] += 1 if "sent" in res.values() else 0
	return out


def on_settings_update(doc, method=None):
	"""Estate Settings: notifications_enabled went from off to on."""
	before = doc.get_doc_before_save()
	if before is not None and not int(before.get("notifications_enabled") or 0) and int(doc.get("notifications_enabled") or 0) and not frappe.flags.in_test:
		frappe.enqueue("estate_ops.whatsapp.balance_catchup.send_all", company=doc.name, enqueue_after_commit=True)
