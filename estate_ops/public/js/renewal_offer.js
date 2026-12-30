frappe.ui.form.on("Renewal Offer", {
	refresh(frm) {
		const call = (method, args) => frappe.call({ method: `estate_ops.rentals.offers.${method}`, args: { name: frm.doc.name, ...args }, callback: () => frm.reload_doc() });
		if (frm.doc.status === "Draft") {
			frm.add_custom_button(__("Send the offer"), () => frappe.confirm(__("Send the offer to the renter now?"), () => call("serve", {})));
		}
		if (frm.doc.status === "Offered") {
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
		if (["Draft", "Offered"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Withdraw"), () => frappe.prompt({ fieldname: "reason", label: __("Why"), fieldtype: "Small Text", reqd: 1 }, (v) => call("withdraw", { reason: v.reason })));
		}
	},
});
