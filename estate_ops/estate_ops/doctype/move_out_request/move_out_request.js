// A Move Out Request is changed only through these actions; the server enforces who may, and the order.
frappe.ui.form.on("Move Out Request", {
	refresh(frm) {
		if (frm.is_new()) return;
		if (frm.doc.exit_form) {
			frm.add_custom_button(__("Print exit form"), () => window.open(frm.doc.exit_form));
		}
		if (!["Estate Manager", "Estate President", "System Manager"].some((r) => frappe.user.has_role(r))) return;
		const call = (method, args) => frappe.call({ method: `estate_ops.portal.moveout.${method}`, args: { name: frm.doc.name, ...args },
			freeze: true, callback: () => frm.reload_doc() });
		if (["Cleared", "Cleared by override"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Complete Move Out"), () => frappe.confirm(
				__("Complete the move-out of {0}? It takes effect on {1}.", [frm.doc.person_name, frappe.datetime.str_to_user(frm.doc.expected_date)]),
				() => call("complete")));
		}
		if (frm.doc.status === "Completed" && !frm.doc.exit_form) {
			frm.add_custom_button(__("Generate exit form"), () => call("generate_exit_form"));
		}
		if (frm.doc.status !== "Cancelled" && !frm.doc.applied_on) {
			frm.add_custom_button(__("Cancel move-out"), () => frappe.prompt(
				[{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 }],
				(values) => call("cancel", values), __("Cancel move-out")));
		}
	},
});
