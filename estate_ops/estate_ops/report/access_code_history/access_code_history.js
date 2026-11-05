frappe.query_reports["Access Code History"] = {
	filters: [
		{ fieldname: "unit", label: __("Unit"), fieldtype: "Link", options: "Unit" },
		{ fieldname: "from_date", label: __("Created from"), fieldtype: "Date", default: frappe.datetime.add_days(frappe.datetime.get_today(), -7) },
		{ fieldname: "to_date", label: __("Created to"), fieldtype: "Date", default: frappe.datetime.get_today() },
		{ fieldname: "code_type", label: __("Type"), fieldtype: "Select", options: "\nStandard\nSpecial" },
		{ fieldname: "status", label: __("Final status"), fieldtype: "Select", options: "\nStill active\nUsed\nExpired\nCancelled" },
	],
};
