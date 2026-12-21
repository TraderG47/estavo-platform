"""Phase 5r: the Services & modules switches arrive. Each existing estate takes its tenant type's defaults, once
(spec 8.1); afterwards only the estate changes them. The tenant type is the site's estavo_tenant_type."""

import frappe

from estate_ops import services


def execute():
	for company in frappe.get_all("Estate Settings", pluck="name"):
		frappe.db.set_value("Estate Settings", company, services.defaults_for(), update_modified=False)
