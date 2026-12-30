"""Announcement reach: counts per sent announcement, never names (spec addendum §5, §6)."""

import frappe
from frappe import _

from estate_ops.announcements import service

ROLES = ("Estate Office", "Estate Administrator", "Estate President", "System Manager", "Finance Office", "Auditor")


def execute(filters=None):
	frappe.only_for(ROLES)
	columns = [{"fieldname": f, "label": _(label), "fieldtype": t, "width": w} for f, label, t, w in (
		("title", "Announcement", "Data", 260), ("sent_on", "Sent", "Datetime", 160), ("recipients", "Audience", "Int", 90),
		("delivered", "Delivered %", "Percent", 100), ("opened", "Opened % (may include automatic e-mail scanners)", "Percent", 230), ("acknowledged", "Acknowledged % (the reliable figure)", "Percent", 200))]
	rows = []
	for n in frappe.get_all("Estate Notice", filters={"type": "Announcement", "status": ["in", ["Sending", "Sent"]]},
			fields=["name", "subject", "posted_on", "reach_counts"], order_by="posted_on desc"):
		c = frappe.parse_json(n.reach_counts) if n.reach_counts else service.counts(n.name)
		share = lambda key: round(100 * c[key] / c["recipients"], 1) if c["recipients"] else 0
		rows.append({"title": n.subject, "sent_on": n.posted_on, "recipients": c["recipients"], "delivered": share("delivered"),
			"opened": share("opened"), "acknowledged": share("acknowledged")})
	return columns, rows
