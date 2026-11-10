frappe.ui.form.on("Payment Gateway Account", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("Test connection"), () =>
			frm.call("test_connection").then((r) => {
				const out = r.message || {};
				frappe.msgprint({ title: out.ok ? __("Connected") : __("Not connected"), message: out.message, indicator: out.ok ? "green" : "red" });
			})
		);
	},
});
