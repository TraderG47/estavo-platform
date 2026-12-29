frappe.ui.form.on("Rent Handover", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.reverses || flt(frm.doc.amount) <= 0 || !(frappe.user.has_role("Finance Office") || frappe.user.has_role("System Manager"))) return;
		frm.add_custom_button(__("Reverse this handover"), () => frappe.prompt(
			{ fieldname: "note", label: __("Why"), fieldtype: "Small Text", reqd: 1 },
			(v) => frappe.call({ method: "estate_ops.rentals.held.reverse_handover", args: { name: frm.doc.name, note: v.note }, callback: (r) => frappe.set_route("Form", "Rent Handover", r.message) })));
	},
});
