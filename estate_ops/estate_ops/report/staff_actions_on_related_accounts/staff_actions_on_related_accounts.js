frappe.query_reports["Staff actions on related accounts"] = {
	filters: [
		{ fieldname: "acted_by", label: __("Acted By"), fieldtype: "Link", options: "User" },
		{ fieldname: "customer", label: __("Customer"), fieldtype: "Link", options: "Customer" },
		{ fieldname: "outcome", label: __("Outcome"), fieldtype: "Select", options: "\nRefused (own household)\nDone by another user\nDone by Administrator" },
		{ fieldname: "from_date", label: __("From"), fieldtype: "Date" },
	],
};
