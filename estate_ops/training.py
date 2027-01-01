"""The practice (training) site: a staging copy of a client with made-up data, for staff to learn on (Gabriel, 1 Jan).

`ops/tenant.py training-site <tenant>` makes the site, and these two functions make it safe and check it:

- `prepare()` switches the estate's notifications off, and refuses anywhere but a staging site.
- `audit()` reports anything that could reach a real person or take real money: notifications on, a contact
  with an e-mail address that is not under the never-delivered `.invalid` domain, or a phone number. The
  nightly reset runs it after every restore, and the ops command refuses to take its reference copy if it
  finds anything.

The site also carries `mute_emails` (set by the ops command), so even a stray message is not sent."""

import frappe

NEVER_DELIVERED = ".invalid"


def _require_staging():
	from estate_ops import demo_seed

	if not demo_seed.is_staging():
		frappe.throw("A practice site is made only on a staging site (estavo_staging is not set).", frappe.PermissionError)


def audit() -> dict:
	"""What on this site could reach a real person. `ok` is true only when nothing can."""
	_require_staging()
	notifications_on = frappe.get_all("Estate Settings", filters={"notifications_enabled": 1}, pluck="name")
	# residents' contacts only: the people the estate writes to (a trainer's own user account is not one of them)
	linked = """select distinct parent from `tabDynamic Link` where parenttype = 'Contact' and link_doctype = 'Customer'"""
	emails = [r[0] for r in frappe.db.sql(f"select email_id from `tabContact Email` where parent in ({linked})")]
	real_emails = [e for e in emails if e and not e.lower().endswith(NEVER_DELIVERED)]
	phones = frappe.db.sql(f"select count(*) from `tabContact Phone` where parent in ({linked})")[0][0]
	out = {"notifications_on": notifications_on, "real_emails": len(real_emails), "phones": phones}
	out["ok"] = not (notifications_on or real_emails or phones)
	return out


def prepare() -> dict:
	"""Notifications off for every estate on the site, then the audit."""
	_require_staging()
	for name in frappe.get_all("Estate Settings", pluck="name"):
		frappe.db.set_value("Estate Settings", name, "notifications_enabled", 0, update_modified=False)
	if not frappe.flags.in_test:
		frappe.db.commit()
	return audit()
