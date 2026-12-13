frappe.query_reports["Not Opted In"] = {
	filters: [{ fieldname: "company", label: __("Estate"), fieldtype: "Link", options: "Company", default: frappe.defaults.get_user_default("Company") }],
};
