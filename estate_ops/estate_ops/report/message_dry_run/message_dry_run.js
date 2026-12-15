frappe.query_reports["Message dry run"] = {
	filters: [
		{ fieldname: "demo_only", label: __("DEMO only"), fieldtype: "Check", default: 0 },
		{ fieldname: "include_monthly", label: __("Include monthly jobs"), fieldtype: "Check", default: 0 },
	],
	onload(report) {
		report.page.set_indicator(__("Sends nothing, changes nothing"), "green");
	},
	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (data && column.fieldname === "recipient" && data.status === "Would send" && !data.demo) {
			value = `<b style="color:#b42318">${value}</b>`;
		}
		return value;
	},
};
