frappe.query_reports["Technology Service Fee Statement"] = {
	filters: [
		{ fieldname: "month", label: __("Month"), fieldtype: "Date", default: frappe.datetime.month_start(), reqd: 1 },
		{ fieldname: "company", label: __("Estate"), fieldtype: "Link", options: "Company" },
	],
};
