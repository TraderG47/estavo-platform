frappe.query_reports["Rent held for owners"] = {
	filters: [
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", default: frappe.defaults.get_user_default("Company"), reqd: 1 },
		{ fieldname: "building", label: __("Building"), fieldtype: "Link", options: "Building" },
		{ fieldname: "owner", label: __("Owner"), fieldtype: "Link", options: "Customer" },
		{ fieldname: "include_settled", label: __("Include owners with nothing held"), fieldtype: "Check" },
	],
	onload(report) {
		if (!frappe.user.has_role("Finance Office") && !frappe.user.has_role("System Manager")) return;
		report.page.add_inner_button(__("Record a handover"), () => {
			const row = (report.data || [])[0] || {};
			frappe.prompt([
				{ fieldname: "building", label: __("Building"), fieldtype: "Link", options: "Building", reqd: 1, default: row.building },
				{ fieldname: "owner_party", label: __("Owner"), fieldtype: "Link", options: "Customer", reqd: 1, default: row.owner },
				{ fieldname: "amount", label: __("Amount handed over"), fieldtype: "Currency", reqd: 1 },
				{ fieldname: "mode_of_payment", label: __("Paid out of (cash or bank)"), fieldtype: "Link", options: "Mode of Payment", reqd: 1 },
				{ fieldname: "reference", label: __("Reference"), fieldtype: "Data" },
				{ fieldname: "note", label: __("Note"), fieldtype: "Small Text" },
			], (v) => frappe.call({
				method: "estate_ops.rentals.held.record_handover",
				args: { company: report.get_filter_value("company"), ...v },
				callback: () => report.refresh(),
			}), __("Record a handover"), __("Record"));
		});
	},
};
