frappe.ui.form.on("Infraction", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.status !== "Proposed") return;
		if (!(frappe.user.has_role("Estate Manager") || frappe.user.has_role("System Manager"))) return;
		frm.add_custom_button(__("Approve and invoice"), () =>
			frappe.confirm(__("Approve this fine and raise the invoice now?"), () =>
				frappe.call({ method: "estate_ops.billing.infraction.approve", args: { name: frm.doc.name }, freeze: true }).then(() => frm.reload_doc())
			)
		).addClass("btn-primary");
		frm.add_custom_button(__("Reject"), () =>
			frappe.prompt({ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 }, (v) =>
				frappe.call({ method: "estate_ops.billing.infraction.reject", args: { name: frm.doc.name, reason: v.reason }, freeze: true }).then(() => frm.reload_doc())
			)
		);
	},
	unit(frm) {
		frm.set_query("responsible_customer", () => ({ query: "estate_ops.billing.infraction.responsible_query", filters: { unit: frm.doc.unit } }));
	},
	offence_type(frm) {
		if (!frm.doc.offence_type) return;
		frappe.db.get_value("Infraction Type", frm.doc.offence_type, "default_amount").then((r) => frm.set_value("amount", r.message.default_amount));
	},
});
