frappe.listview_settings["WhatsApp Template Status"] = {
	add_fields: ["status", "category"],
	get_indicator(doc) {
		const colours = { APPROVED: "green", PENDING: "orange", IN_APPEAL: "orange", REJECTED: "red", PAUSED: "red", DISABLED: "red" };
		return [__(doc.status), colours[doc.status] || "gray", "status,=," + doc.status];
	},
	onload(listview) {
		const allowed = frappe.user.has_role("Estate Manager") || frappe.user.has_role("Estate President") || frappe.user.has_role("System Manager");
		if (!allowed) return;
		listview.page.add_inner_button(__("Refresh from Meta"), () => {
			frappe.call({ method: "estate_ops.whatsapp.template_api.refresh_statuses", freeze: true }).then(() => listview.refresh());
		});
	},
};
