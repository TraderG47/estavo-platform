// Decision 43: ownership is of the whole building or unit by unit. One action turns the first into the second.
frappe.ui.form.on("Building", {
	refresh(frm) {
		rent_payee_button(frm);
		if (frm.is_new() || !(frm.doc.owner_customer || frm.doc.owner_contact)) return;
		if (["Standalone", "Undeveloped plot"].includes(frm.doc.building_type)) return; // single-unit: the owner stays here
		if (!["Estate Administrator", "System Manager"].some((r) => frappe.user.has_role(r))) return;
		frm.add_custom_button(__("Convert to unit ownership"), () => frappe.prompt(
			[{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1,
				description: __("The building owner is written on every unit and removed from the building.") }],
			({ reason }) => frappe.call({ method: "estate_ops.utils.ownership.convert_to_unit_ownership",
				args: { building: frm.doc.name, reason }, freeze: true, callback: () => frm.reload_doc() }),
			__("Convert to unit ownership"), __("Convert")), __("Actions"));
	},
});

// Rentals R1b: the rent payee. The bank says who holds the account; the person types that name back to confirm it.
function rent_payee_button(frm) {
	if (frm.is_new() || !["Estate President", "Estate Administrator", "Finance Office", "System Manager"].some((r) => frappe.user.has_role(r))) return;
	frm.add_custom_button(frm.doc.payee_account ? __("Change rent payee") : __("Set rent payee"), async () => {
		const banks = await frappe.xcall("estate_ops.rentals.payee.banks").catch(() => null);
		if (!banks) return;
		const d = new frappe.ui.Dialog({
			title: __("Rent payee for {0}", [frm.doc.name]),
			fields: [
				{ fieldname: "bank_code", fieldtype: "Select", label: __("Bank"), reqd: 1, options: banks.map((b) => ({ label: b.name, value: b.code })) },
				{ fieldname: "account_number", fieldtype: "Data", label: __("Account number (10 digits)"), reqd: 1 },
				{ fieldname: "holder", fieldtype: "Data", label: __("The bank says the account is held by"), read_only: 1 },
				{ fieldname: "confirmed_name", fieldtype: "Data", label: __("Type that name to confirm it is the owner's account"), hidden: 1 },
				{ fieldname: "reason", fieldtype: "Small Text", label: frm.doc.payee_account ? __("Why is the payee changing?") : __("Reason (needed if the account is not an owner's, for example a managing agent)"),
					reqd: frm.doc.payee_account ? 1 : 0, description: __("The Estate President must approve this before anything changes. It applies to payments started from then on; payments already started keep the account they began with.") },
			],
			primary_action_label: __("Look up the account"),
			async primary_action(v) {
				if (!d.looked_up) {
					const r = await frappe.xcall("estate_ops.rentals.payee.lookup", { building: frm.doc.name, bank_code: v.bank_code, account_number: v.account_number });
					d.set_value("holder", r.account_name); d.set_df_property("confirmed_name", "hidden", 0); d.set_df_property("confirmed_name", "reqd", 1);
					d.looked_up = true; d.get_primary_btn().text(__("Send for approval")); return;
				}
				const r = await frappe.xcall("estate_ops.rentals.payee.save", { building: frm.doc.name, bank_code: v.bank_code, account_number: v.account_number,
					confirmed_name: v.confirmed_name, reason: v.reason || "" });
				d.hide(); frappe.msgprint({ title: __("Sent for approval"), message: r.message + (r.warning ? "<br><br><b>" + frappe.utils.escape_html(r.warning) + "</b>" : ""), indicator: r.warning ? "orange" : "green" });
				frm.reload_doc();
			},
		});
		d.show();
	}, __("Actions"));
}
