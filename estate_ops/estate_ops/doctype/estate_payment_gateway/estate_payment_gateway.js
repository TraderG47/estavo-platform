frappe.ui.form.on("Estate Payment Gateway", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("Test connection"), () =>
			frm.call("test_connection").then((r) => {
				const out = r.message || {};
				frappe.msgprint({ title: out.ok ? __("Connected") : __("Not connected"), message: out.message, indicator: out.ok ? "green" : "red" });
			})
		);
		if (frappe.user.has_role("ESTAVO Master") || frappe.user.has_role("System Manager")) {
			frm.add_custom_button(__("Test Paystack"), () => estavo_test_paystack(frm, 0));
		}
	},
});

function estavo_test_paystack(frm, send_webhook) {
	frm.call({ method: "test_paystack", doc: frm.doc, args: { send_webhook }, freeze: true, freeze_message: __("Testing Paystack...") }).then((r) => {
		const out = r.message || {};
		const rows = (out.checks || [])
			.map((c) => `<tr><td style="white-space:nowrap">${c.ok ? "✅" : "❌"} <b>${frappe.utils.escape_html(c.name)}</b></td><td>${frappe.utils.escape_html(c.detail || "")}</td></tr>`)
			.join("");
		const d = new frappe.ui.Dialog({
			title: out.ok ? __("Paystack: all checks passed") : __("Paystack: a check failed"),
			fields: [{ fieldtype: "HTML", options: `<table class="table table-bordered">${rows}</table>` }],
			primary_action_label: send_webhook ? __("Close") : __("Send test webhook"),
			primary_action() {
				d.hide();
				if (!send_webhook) estavo_test_paystack(frm, 1);
			},
		});
		d.show();
	});
}
