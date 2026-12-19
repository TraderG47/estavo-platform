frappe.query_reports["Collections and Fees"] = {
	filters: [
		{ fieldname: "company", label: __("Estate"), fieldtype: "Link", options: "Company" },
		{ fieldname: "from_date", label: __("From"), fieldtype: "Date", default: frappe.datetime.add_months(frappe.datetime.month_start(), -11) },
		{ fieldname: "to_date", label: __("To"), fieldtype: "Date", default: frappe.datetime.get_today() },
	],
};
