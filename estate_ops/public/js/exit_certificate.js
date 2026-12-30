frappe.ui.form.on("Exit Certificate", {
	refresh(frm) {
		if (frm.doc.certificate_file) frm.add_custom_button(__("Open the certificate (PDF)"), () => window.open(frm.doc.certificate_file));
		if (frm.doc.status !== "Withdrawn") {
			frm.add_custom_button(__("Withdraw"), () => frappe.prompt({ fieldname: "reason", label: __("Why"), fieldtype: "Small Text", reqd: 1 },
				(v) => frappe.call({ method: "estate_ops.rentals.exits.withdraw", args: { name: frm.doc.name, reason: v.reason }, callback: () => frm.reload_doc() })));
		}
	},
});
