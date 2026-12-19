// Approve or reject (Estate President only; nobody decides their own request).
frappe.ui.form.on("Approval Request", {
	refresh(frm) {
		if (frm.doc.status !== "Pending" || frm.doc.requested_by === frappe.session.user) return;
		if (!frappe.user.has_role("Estate President") && !frappe.user.has_role("ESTAVO Master")) return;
		frm.add_custom_button(__("Approve"), () => frappe.prompt({ fieldname: "reason", fieldtype: "Small Text", label: __("Note (optional)") },
			(v) => frappe.call("estate_ops.approvals.approve", { name: frm.doc.name, reason: v.reason }).then(() => frm.reload_doc()), __("Approve")));
		frm.add_custom_button(__("Reject"), () => frappe.prompt({ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
			(v) => frappe.call("estate_ops.approvals.reject", { name: frm.doc.name, reason: v.reason }).then(() => frm.reload_doc()), __("Reject")));
	},
});
