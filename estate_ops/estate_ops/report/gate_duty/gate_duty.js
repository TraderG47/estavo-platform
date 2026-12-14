frappe.query_reports["Gate Duty"] = {
	get_datatable_options(options) {
		return Object.assign(options, { checkboxColumn: true });
	},
	onload(report) {
		const act = (label, method) => report.page.add_inner_button(__(label), () => {
			const picked = report.datatable.rowmanager.getCheckedRows().map((i) => report.data[i]);
			if (picked.length !== 1) return frappe.msgprint(__("Tick one guard first."));
			frappe.prompt({ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 }, (values) => {
				frappe.call({ method: "estate_ops.access.guard_admin." + method, args: { guard: picked[0].guard, reason: values.reason } })
					.then(() => { frappe.show_alert(__("Done")); report.refresh(); });
			}, __(label) + ": " + picked[0].full_name);
		});
		act("End session", "end_session");
		act("Cancel key", "cancel_key");
		act("Reset key limit", "reset_key_limit");
	},
};
