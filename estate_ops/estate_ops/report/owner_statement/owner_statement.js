frappe.query_reports["Owner statement"] = { filters: [
	{ fieldname: "owner", label: __("Owner"), fieldtype: "Link", options: "Customer", reqd: 1 },
	{ fieldname: "start", label: __("From"), fieldtype: "Date", reqd: 1, default: frappe.datetime.add_months(frappe.datetime.month_start(), -1) },
	{ fieldname: "end", label: __("To"), fieldtype: "Date", reqd: 1, default: frappe.datetime.add_days(frappe.datetime.month_start(), -1) },
] };
