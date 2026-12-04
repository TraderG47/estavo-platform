frappe.ui.form.on("Infraction", {
	refresh(frm) {
		if (frm.is_new()) return;
		const call = (method, args) => frappe.call({ method: `estate_ops.billing.infraction.${method}`, args: { name: frm.doc.name, ...args }, freeze: true }).then(() => frm.reload_doc());
		const manager = frappe.user.has_role("Estate Manager") || frappe.user.has_role("Estate President") || frappe.user.has_role("System Manager");
		if (frm.doc.status === "Proposed") {
			if (manager) {
				frm.add_custom_button(__("Declare and invoice"), () =>
					frappe.confirm(__("Declare this fine and raise the invoice now?"), () => call("declare"))
				).addClass("btn-primary");
			}
			frm.add_custom_button(__("Withdraw"), () =>
				frappe.prompt({ fieldname: "reason", fieldtype: "Small Text", label: __("Reason (optional)") }, (v) => call("withdraw", { reason: v.reason || "" }))
			);
		} else if (frm.doc.status === "Declared" && manager) {
			frm.add_custom_button(__("Reverse with credit note"), () =>
				frappe.prompt({ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 }, (v) => call("reverse", { reason: v.reason }))
			);
		}
	},
	unit(frm) {
		frm.set_query("responsible_customer", () => ({ query: "estate_ops.billing.infraction.responsible_query", filters: { unit: frm.doc.unit } }));
	},
});
