frappe.query_reports["Access Holds"] = {
	filters: [
		{ fieldname: "company", label: __("Estate"), fieldtype: "Link", options: "Company" },
		{ fieldname: "block", label: __("Block"), fieldtype: "Link", options: "Block" },
		{ fieldname: "status", label: __("Status"), fieldtype: "Select", options: "\nActive\nLifted – awaiting payment\nClosed" },
	],
};
