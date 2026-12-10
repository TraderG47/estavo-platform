frappe.ui.form.on("Estate Payment Gateway", {
	refresh(frm) {
		if (frm.is_new()) return;
		if (frappe.user.has_role("System Manager") && frm.doc.provider === "Squad") {
			frm.add_custom_button(__("Top up pool to target"), () => {
				const target = frm.doc.target_pool_size || 0, made = frm.doc.pool_accounts_created || 0;
				frappe.confirm(
					__("Provision Squad transfer accounts up to the target of {0}? {1} are recorded as created. This calls Squad's API once per new account (about a quarter of a second apart) and cannot be undone.", [target, made]),
					() => frm.call("top_up_pool").then((r) => frappe.msgprint({ title: __("Top up pool"), message: (r.message || {}).message, indicator: (r.message || {}).started ? "green" : "orange" }))
				);
			}, __("Pool"));
		}
		frm.add_custom_button(__("Test connection"), () =>
			frm.call("test_connection").then((r) => {
				const out = r.message || {};
				frappe.msgprint({ title: out.ok ? __("Connected") : __("Not connected"), message: out.message, indicator: out.ok ? "green" : "red" });
			})
		);
	},
});
