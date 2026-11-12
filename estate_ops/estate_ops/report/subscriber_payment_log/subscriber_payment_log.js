frappe.query_reports["Subscriber Payment Log"] = {
	filters: [
		{ fieldname: "customer", label: __("Customer"), fieldtype: "Link", options: "Customer" },
		{ fieldname: "unit", label: __("Unit"), fieldtype: "Link", options: "Unit" },
		{ fieldname: "from_date", label: __("From"), fieldtype: "Date", default: frappe.datetime.add_months(frappe.datetime.get_today(), -3) },
		{ fieldname: "to_date", label: __("To"), fieldtype: "Date", default: frappe.datetime.get_today() },
		{
			fieldname: "status", label: __("Status"), fieldtype: "Select",
			options: ["", "PENDING", "MISMATCH", "SUCCESS", "EXPIRED", "FAILED", "NEEDS_REVIEW"].join("\n"),
		},
	],
};
