// A Move Out Request is changed only through these actions; the server enforces who may, and the order.
frappe.ui.form.on("Move Out Request", {
	refresh(frm) {
		if (frm.is_new()) return;
		if (frm.doc.exit_form) {
			frm.add_custom_button(__("Print exit form"), () => window.open(frm.doc.exit_form));
		}
		if (frm.doc.refund_status === "Due" && ["Finance Office", "Estate Administrator", "System Manager"].some((r) => frappe.user.has_role(r))) {
			frm.add_custom_button(__("Record refund paid"), () => frappe.prompt([
				{ fieldname: "reference_no", fieldtype: "Data", label: __("Bank transfer reference"), reqd: 1 },
				{ fieldname: "paid_on", fieldtype: "Date", label: __("Date paid"), reqd: 1, default: frappe.datetime.get_today() },
				{ fieldname: "paid_from", fieldtype: "Link", options: "Account", label: __("Paid from (bank account)"), reqd: 1,
					get_query: () => ({ filters: { company: frm.doc.company, is_group: 0, account_type: ["in", ["Bank", "Cash"]] } }) },
				{ fieldname: "amount", fieldtype: "Currency", label: __("Amount"), reqd: 1, default: frm.doc.credit_amount },
			], (values) => frappe.call({ method: "estate_ops.billing.transfers.record_refund_paid", args: { name: frm.doc.name, ...values },
				freeze: true, callback: () => frm.reload_doc() }), __("Record refund paid")));
		}
		if (frm.doc.status === "Awaiting landlord clearance" && frappe.user.has_role("Estate President")) {
			frm.add_custom_button(__("Override landlord clearance"), () => frappe.prompt(
				[{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 }],
				(values) => frappe.call({ method: "estate_ops.portal.moveout.override", args: { name: frm.doc.name, ...values },
					freeze: true, callback: () => frm.reload_doc() }), __("Override landlord clearance")));
		}
		if (!["Estate Administrator", "System Manager"].some((r) => frappe.user.has_role(r))) return;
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
