frappe.ui.form.on("Rent Review", {
	refresh(frm) {
		const call = (method, args) => frappe.call({ method: `estate_ops.rentals.reviews.${method}`, args: { name: frm.doc.name, ...args }, callback: () => frm.reload_doc() });
		if (frm.doc.status === "Draft") {
			frm.add_custom_button(__("Serve the notice"), () => frappe.confirm(__("Send the notice to the renter now? The notice period starts today."), () => call("serve", {})));
		}
		if (frm.doc.status === "Objected") {
			frm.add_custom_button(__("Confirm the new rent"), () => frappe.prompt({ fieldname: "note", label: __("What was agreed, or why it goes ahead"), fieldtype: "Small Text", reqd: 1 }, (v) => call("confirm", { note: v.note })));
		}
		if (["Draft", "Notice served", "Accepted", "Objected"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Withdraw"), () => frappe.prompt({ fieldname: "reason", label: __("Why"), fieldtype: "Small Text", reqd: 1 }, (v) => call("withdraw", { reason: v.reason })));
		}
	},
});
