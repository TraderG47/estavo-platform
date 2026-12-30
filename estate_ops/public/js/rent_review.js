frappe.ui.form.on("Rent Review", {
	refresh(frm) {
		const call = (method, args) => frappe.call({ method: `estate_ops.rentals.reviews.${method}`, args: { name: frm.doc.name, ...args }, callback: () => frm.reload_doc() });
		if (frm.doc.status === "Draft") {
			frm.add_custom_button(__("Serve the notice"), () => frappe.confirm(__("Send the notice to the renter now? The notice period starts today."), () => call("serve", {})));
		}
		if (frm.doc.status === "Notice served") {
			frm.add_custom_button(__("Record service by hand or post"), () => frappe.prompt([
				{ fieldname: "how", label: __("How"), fieldtype: "Select", options: ["By hand", "By post"], reqd: 1 },
				{ fieldname: "served_on", label: __("Served on"), fieldtype: "Date", reqd: 1, default: frappe.datetime.get_today() },
				{ fieldname: "scan", label: __("Scan of the served copy"), fieldtype: "Attach", reqd: 1 },
			], (v) => call("record_service", v), __("Record service")));
			frm.add_custom_button(__("Record the renter's written acceptance"), () => frappe.prompt([
				{ fieldname: "note", label: __("Who accepted, when, and how"), fieldtype: "Small Text", reqd: 1 },
				{ fieldname: "scan", label: __("Scan or copy (optional)"), fieldtype: "Attach" },
			], (v) => call("record_acceptance", v), __("Record acceptance")));
		}
		if (frm.doc.status === "Objected") {
			frm.add_custom_button(__("Confirm the new rent"), () => frappe.prompt({ fieldname: "note", label: __("What was agreed, or why it goes ahead"), fieldtype: "Small Text", reqd: 1 }, (v) => call("confirm", { note: v.note })));
		}
		if (["Draft", "Notice served", "Accepted", "Objected"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Withdraw"), () => frappe.prompt({ fieldname: "reason", label: __("Why"), fieldtype: "Small Text", reqd: 1 }, (v) => call("withdraw", { reason: v.reason })));
		}
	},
});
