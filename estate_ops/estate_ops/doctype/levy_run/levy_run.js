frappe.ui.form.on("Levy Run", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.status === "Run") return;
		const allowed = frappe.user.has_role("Estate Manager") || frappe.user.has_role("Estate President") || frappe.user.has_role("System Manager");
		if (!allowed) return;
		frm.add_custom_button(__("Run levy (invoice every matching unit)"), () => {
			frappe.confirm(__("Invoice every matching unit now? This cannot be undone."), () =>
				frappe.call({ method: "estate_ops.billing.levy.run_levy", args: { name: frm.doc.name }, freeze: true }).then(() => frm.reload_doc())
			);
		});
	},
});
