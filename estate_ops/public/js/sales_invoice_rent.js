// Rent late fees: an unpaid late-fee invoice can be waived (cancelled) with a reason; above the estate's waiver limit the request waits for the Estate President.
frappe.ui.form.on("Sales Invoice", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.docstatus !== 1 || !frm.doc.rent_late_fee) return;
		frm.dashboard.add_comment(__("This is a rent late fee, paid to the building's payee with the rent."), "blue", true);
		if (flt(frm.doc.outstanding_amount) < flt(frm.doc.grand_total)) return;  // part paid: it cannot be waived
		frm.add_custom_button(__("Waive this late fee"), () => frappe.prompt({ fieldname: "reason", fieldtype: "Small Text", label: __("Why is it waived?"), reqd: 1 },
			(v) => frappe.call({ method: "estate_ops.rentals.invoicing.waive_late_fee", args: { invoice: frm.doc.name, reason: v.reason }, freeze: true }).then(() => frm.reload_doc()),
			__("Waive the late fee")));
	},
});
