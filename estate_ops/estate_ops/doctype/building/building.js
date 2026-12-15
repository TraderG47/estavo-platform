// Decision 43: ownership is of the whole building or unit by unit. One action turns the first into the second.
frappe.ui.form.on("Building", {
	// decision 45: a new Willcrown building starts ticked; staff can untick it before saving
	block(frm) {
		if (frm.is_new()) frm.set_value("occupant_services_only", frm.doc.block === "Willcrown Estate Community" ? 1 : 0);
	},
	refresh(frm) {
		if (frm.is_new() || !(frm.doc.owner_customer || frm.doc.owner_contact)) return;
		if (["Standalone", "Undeveloped plot"].includes(frm.doc.building_type)) return; // single-unit: the owner stays here
		if (!["Estate Manager", "Estate President", "System Manager"].some((r) => frappe.user.has_role(r))) return;
		frm.add_custom_button(__("Convert to unit ownership"), () => frappe.prompt(
			[{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1,
				description: __("The building owner is written on every unit and removed from the building.") }],
			({ reason }) => frappe.call({ method: "estate_ops.utils.ownership.convert_to_unit_ownership",
				args: { building: frm.doc.name, reason }, freeze: true, callback: () => frm.reload_doc() }),
			__("Convert to unit ownership"), __("Convert")), __("Actions"));
	},
});
