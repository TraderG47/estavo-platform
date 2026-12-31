"""What the resident is told about their internet service (spec netavo section 6).

* **Off:** only after NETAVO confirms the hold on the network (`hold.applied`), never before, and never after `hold.failed`: "Your internet service has been paused by the Estate Office because of
  <reason in plain words>. To restore it: <action>." For unpaid estate dues the action is the same Pay link used everywhere in ESTAVO, with the amount.
* **Back:** only when the service is really on again (`service.restored`, or a status read showing `active`), never on `hold.released`: releasing ESTAVO's hold does not restore a service that
  something else (an unpaid provider bill) still keeps off. Until then the notice says the internet is being restored, or that the provider also needs payment.
* **The ISP's own suspension:** "Your internet provider also needs payment. Please pay your provider directly." (collection mode `none`: ESTAVO never takes internet money, and shows no account numbers).
* The same words go to the resident's portal (`resident_notice`) and by e-mail to the Primary Resident and the Deputy (`send_pending`). WhatsApp follows once Meta has approved a template for these
  two messages (Q12): nothing is sent on WhatsApp without one. A message is held while the estate's notifications are off, and goes at the next daily run once they are on (the hold is not marked).
* The estate office's own contact is the one in Estate Settings, so the resident can always call."""
import frappe
from frappe import _
from frappe.utils import escape_html, now_datetime

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

HOLD, LINK = "ISP Hold", "ISP Service Link"
OFF_KEY, BACK_KEY = "internet_paused", "internet_restored"
REASONS = {
	"estate_dues_unpaid": "unpaid estate dues", "estate_fine_unpaid": "an unpaid fine", "estate_access_hold": "an access hold on your account", "vacated": "the unit being vacated",
	"owner_request": "a request from the unit's owner", "community_request": "a decision of the community", "security": "a security matter", "maintenance": "maintenance work",
	"legal": "a legal matter", "customer_request": "your own request", "other": "a decision of the Estate Office",
}
ISP_ALSO = "Your internet provider also needs payment. Please pay your provider directly."


def reason_words(code: str) -> str:
	return REASONS.get(code or "", "a decision of the Estate Office")


def _contact_line(company) -> str:
	email = (get_setting(company, "office_email") or "").strip()
	return f"Estate Office: {email}" if email else ""


def owed(customer) -> float:
	from estate_ops.whatsapp import balance_catchup

	return balance_catchup.owed(customer)


def _household(unit) -> list:
	"""[(contact, customer)] for the Primary Resident and the Deputy of the unit now."""
	return [(r.contact, r.customer) for r in frappe.get_all("Unit Occupant", filters={"parenttype": "Unit", "parent": unit, "role": ["in", ["Primary Resident", "Deputy"]], "active_to": ["is", "not set"]},
	        fields=["contact", "customer"], order_by="is_primary desc") if r.contact]


def _isp_also(link) -> bool:
	return "billing" in (link.suspension_reasons or "")


def off_text(hold, link, amount: float = 0, pay_url: str = "") -> str:
	"""The words for a hold the network has applied."""
	from estate_ops.utils.money import naira

	text = f"Your internet service has been paused by the Estate Office because of {reason_words(hold.reason_code)}."
	if hold.reason_code == "estate_dues_unpaid" and amount > 0:
		text += f" To restore it: pay estate dues, {naira(amount)}" + (f" ({pay_url})." if pay_url else ".")
	else:
		text += f" To restore it, please contact the estate office. {_contact_line(hold.company)}".rstrip()
	if _isp_also(link):
		text += " " + ISP_ALSO
	return text


def resident_notice(unit: str) -> dict | None:
	"""What the unit's portal page shows about the internet, or None. Reads only what NETAVO has confirmed."""
	link = frappe.db.get_value(LINK, {"unit": unit, "active": 1}, ["name", "company", "effective_status", "suspension_reasons"], as_dict=True)
	if not link or frappe.db.get_value(LINK, link.name, "out_of_scope"):
		return None
	hold = frappe.db.get_value(HOLD, {"link": link.name, "state": ["in", ("Active", "Released")]}, ["name", "state", "reason_code", "company", "network_applied_on", "placed_notice_on", "restored_notice_on", "not_ours_since"],
	                           as_dict=True, order_by="creation desc")
	link = frappe._dict(link)
	if hold and hold.state == "Active" and hold.network_applied_on:
		customer = (_household(unit) or [(None, None)])[0][1]
		amount, url = 0.0, ""
		if hold.reason_code == "estate_dues_unpaid" and customer:
			from estate_ops.portal import paylink

			amount, url = owed(customer), paylink.pay_url(customer)
		return {"kind": "off", "text": off_text(hold, link, amount, ""), "pay_url": url if amount > 0 else "", "amount": amount}
	if hold and hold.state == "Released" and hold.placed_notice_on and not hold.restored_notice_on and link.effective_status not in ("active", ""):
		if _isp_also(link):
			return {"kind": "isp", "text": "Payment received. " + ISP_ALSO, "pay_url": "", "amount": 0}
		return {"kind": "restoring", "text": "Payment received. Your internet will be restored shortly.", "pay_url": "", "amount": 0}
	if link.effective_status not in ("active", "") and _isp_also(link):
		return {"kind": "isp", "text": ISP_ALSO, "pay_url": "", "amount": 0}
	return None


def _mail(company, contact, key, hold_name, subject, text, pay_url="") -> bool:
	from estate_ops.whatsapp import notify

	body = f"<p>{escape_html(text)}</p>" + (f'<p><a href="{escape_html(pay_url)}">Pay now</a></p>' if pay_url else "")
	out = notify.send(key, company, contact, [], auto=False, subject=subject, email_body=body, reference=(HOLD, hold_name), dedupe_days=3650)
	return "sent" in out.values() or "duplicate" in out.values()


def send_pending(company: str | None = None) -> dict:
	"""Tell residents what has been confirmed and not yet told. Held (and unmarked) while the estate's notifications are off."""
	from estate_ops.whatsapp import notify

	out = {"off": 0, "back": 0, "held": 0}
	for hold in frappe.get_all(HOLD, filters={"state": ["in", ("Active", "Released")], **({"company": company} if company else {})},
	                           fields=["name", "state", "company", "unit", "link", "reason_code", "network_applied_on", "placed_notice_on", "restored_notice_on", "not_ours_since"]):
		if hold.not_ours_since:
			continue
		kind = "off" if hold.state == "Active" and hold.network_applied_on and not hold.placed_notice_on else None
		link = frappe._dict(frappe.db.get_value(LINK, hold.link, ["effective_status", "suspension_reasons", "out_of_scope"], as_dict=True) or {})
		if hold.state == "Released" and hold.placed_notice_on and not hold.restored_notice_on and link.effective_status == "active":
			kind = "back"
		if not kind or link.out_of_scope:
			continue
		if not notify.enabled(hold.company):
			out["held"] += 1
			continue
		household = _household(hold.unit)
		if kind == "off":
			full = frappe._dict({**hold, "company": hold.company})
			cust = household[0][1] if household else None
			amount = owed(cust) if cust and hold.reason_code == "estate_dues_unpaid" else 0.0
			from estate_ops.portal import paylink

			url = paylink.pay_url(cust) if amount > 0 else ""
			text, subject, key, field = off_text(full, link, amount, url), _("Your internet service has been paused"), OFF_KEY, "placed_notice_on"
		else:
			text, subject, key, field, url = _("Your internet service is back on. Thank you."), _("Your internet service is back"), BACK_KEY, "restored_notice_on", ""
		sent = [_mail(hold.company, contact, key, hold.name, subject, str(text), url) for contact, _c in household]
		if any(sent):
			frappe.db.set_value(HOLD, hold.name, field, now_datetime(), update_modified=False)
			out[kind] += 1
	return out
