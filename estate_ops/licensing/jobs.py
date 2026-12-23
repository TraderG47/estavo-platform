"""The licence's daily job (spec 9.2): warnings at 30, 14, 7 and 1 days, once each per licence, to the tenant's
Estate Administrators (system notification and e-mail). The platform digest reads every site's state from the ops
host (ops/license.py digest); nothing is sent to Flexsource from here except the invalid-licence alert (api.py)."""

import frappe
from frappe.installer import update_site_config

from estate_ops.licensing import api, core

CONF_SENT = "estavo_licence_warnings_sent"  # {serial: [30, 14, ...]}
RECIPIENT_ROLES = ("Estate President", "Estate Administrator")


def recipients() -> list:
	from estate_ops import roles

	return roles.users_with(RECIPIENT_ROLES)


def daily():
	api.clear_cache()
	st = api.state()
	if not st.valid or st.serial is None:
		return
	sent_all = frappe.get_site_config().get(CONF_SENT) or {}
	sent = set(sent_all.get(st.serial) or [])
	due = core.warning_due(st, sent)
	crossed = set(core.crossed(st))
	if crossed - sent:
		update_site_config(CONF_SENT, {st.serial: sorted(sent | crossed)})  # only the current licence is kept
	if due:
		send_warning(st, due)


def warning_text(st: core.State, days: int) -> tuple:
	when = frappe.utils.formatdate(st.expiry)
	subject = f"ESTAVO licence expires on {when}"
	body = [f"The ESTAVO licence for this estate expires on {when} ({days} day{'s' if days != 1 else ''})."]
	if days <= core.CUTOFF_DAYS:
		body.append("Online payment by residents is now closed until the licence is renewed.")
	else:
		body.append(f"Online payment by residents closes on {frappe.utils.formatdate(st.cutoff_on)}.")
	body.append(f"Without renewal, the service will be put on hold on {frappe.utils.formatdate(st.hold_from)}.")
	body.append("Contact Flexsource for ESTAVO renewal.")
	return subject, body


def send_warning(st: core.State, days: int):
	subject, body = warning_text(st, days)
	users = recipients()
	for user in users:
		frappe.get_doc({"doctype": "Notification Log", "for_user": user, "type": "Alert", "subject": subject,
		                "email_content": " ".join(body)}).insert(ignore_permissions=True)
	if users:
		from estate_ops import mailsetup

		frappe.sendmail(recipients=users, sender=mailsetup.sender("alerts"), subject=subject, message="<p>" + "</p><p>".join(body) + "</p>")
	# WhatsApp through the generic platform template arrives with the template set (open decision 1)
