frappe.ui.form.on("Lease Move Out", {
	refresh(frm) {
		const call = (method, args) => frappe.call({ method: method === "issue_certificate_for" ? "estate_ops.rentals.exits.issue_certificate" : `estate_ops.rentals.moveout.${method}`, args: { name: frm.doc.name, ...args }, callback: () => frm.reload_doc() });
		frm.add_custom_button(__("Statement (PDF)"), () => frappe.call({ method: "estate_ops.rentals.moveout.statement_pdf", args: { name: frm.doc.name } }).then((r) => { window.open(r.message); frm.reload_doc(); }));
		if (frm.doc.status === "Settled" && !frm.doc.certificate) {
			frm.add_custom_button(__("Issue the certificate"), () => frappe.prompt([
				{ fieldname: "balance_cleared", fieldtype: "Check", label: __("The renter has now paid the balance") },
				{ fieldname: "issue_with_balance", fieldtype: "Check", label: __("Ask for approval to issue it with the balance marked") },
				{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason for issuing with a balance (recorded; the approver sees it)"), depends_on: "issue_with_balance" },
			], (v) => call("issue_certificate_for", v), __("Issue the certificate")));
		}
		if (frm.doc.status !== "Recorded") return;
		frm.add_custom_button(__("Refresh the figures"), () => call("refresh_statement", {}));
		frm.add_custom_button(__("Agree deductions"), () => frappe.prompt([{ fieldname: "rows", fieldtype: "Table", label: __("Deductions"), reqd: 0, fields: [
			{ fieldname: "description", fieldtype: "Data", label: __("What for"), in_list_view: 1, reqd: 1 },
			{ fieldname: "amount", fieldtype: "Currency", label: __("Amount"), in_list_view: 1, reqd: 1 }], data: (frm.doc.deductions || []).map((d) => ({ description: d.description, amount: d.amount })) }],
			(v) => call("set_deductions", { rows: JSON.stringify(v.rows || []) }), __("Agreed deductions")));
		frm.add_custom_button(__("Mark as settled and issue the certificate"), () => frappe.prompt([
			{ fieldname: "how", fieldtype: "Small Text", label: __("How the deposit and any balance were settled (offline)"), reqd: 1 },
			{ fieldname: "balance_cleared", fieldtype: "Check", label: __("The renter has paid any balance owed"), default: flt(frm.doc.net_amount) > 0 ? 0 : 1 },
			{ fieldname: "issue_with_balance", fieldtype: "Check", label: __("If a balance is owed, ask for approval to issue the certificate with the balance marked") },
			{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason for issuing with a balance (recorded; the approver sees it)"), depends_on: "issue_with_balance" },
		], (v) => frappe.call({ method: "estate_ops.rentals.exits.settle_and_certify", args: Object.assign({ name: frm.doc.name }, v) }).then((r) => {
			if (r.message.pending) frappe.msgprint({ title: __("Waiting for approval"), message: __("The request to issue the certificate with the balance is waiting for approval. It is issued when approved."), indicator: "blue" });
			else if (r.message.blocked) frappe.msgprint({ title: __("No certificate yet"), message: __("{0} is still owed, so the certificate is held back. Use Issue the certificate when it is paid, or issue it with the balance and a reason.", [format_currency(r.message.owed, "NGN")]), indicator: "orange" });
			frm.reload_doc();
		}), __("Settle")));
	},
});
