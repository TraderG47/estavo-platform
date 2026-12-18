"""Phase 2: each existing estate records its template starter set once, from the site's tenant type (spec 5)."""

import frappe


def execute():
	kind = frappe.conf.get("estavo_tenant_type") or "estate"
	for company in frappe.get_all("Estate Settings", filters={"wa_template_set": ["in", ("", None)]}, pluck="name"):
		frappe.db.set_value("Estate Settings", company, "wa_template_set", kind if kind in ("estate", "rental") else "estate", update_modified=False)
