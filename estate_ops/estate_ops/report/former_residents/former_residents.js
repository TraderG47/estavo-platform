frappe.query_reports["Former Residents"] = {
	filters: [
		{ fieldname: "from_date", label: __("Moved out from"), fieldtype: "Date" },
		{ fieldname: "to_date", label: __("Moved out to"), fieldtype: "Date" },
		{ fieldname: "owing", label: __("Balance outstanding only"), fieldtype: "Check" },
		{ fieldname: "review_due", label: __("Retention review due only"), fieldtype: "Check" },
	],
};
