// Decided only through these actions; the server enforces who may.
frappe.ui.form.on("Ownership Change Request", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.status !== "Submitted") return;
		if (!["Estate Manager", "Estate President", "System Manager"].some((r) => frappe.user.has_role(r))) return;
		const call = (method, args) => frappe.call({ method: `estate_ops.portal.ownership.${method}`, args: { name: frm.doc.name, ...args },
			freeze: true, callback: () => frm.reload_doc() });
		frm.add_custom_button(__("Approve"), () => frappe.confirm(__("Approve this change of ownership?"), () => call("approve")));
		frm.add_custom_button(__("Reject"), () => frappe.prompt([{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 }],
			(values) => call("reject", values), __("Reject")));
	},
});
