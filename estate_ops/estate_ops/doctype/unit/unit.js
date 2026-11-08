frappe.ui.form.on("Unit", {
	refresh(frm) {
		if (frm.is_new()) return;
		if (!["Estate Office", "Estate Manager", "System Manager"].some((r) => frappe.user.has_role(r))) return;

		frm.add_custom_button(__("Onboard Resident"), () => {
			const dialog = new frappe.ui.Dialog({
				title: __("Onboard Resident"),
				fields: [
					{ fieldname: "first_name", fieldtype: "Data", label: __("First Name"), reqd: 1 },
					{ fieldname: "last_name", fieldtype: "Data", label: __("Last Name") },
					{ fieldname: "mobile_no", fieldtype: "Data", label: __("WhatsApp / Mobile Number"), reqd: 1 },
					{
						fieldname: "role",
						fieldtype: "Select",
						label: __("Role"),
						options: "Primary Resident\nHousehold\nStaff",
						default: "Household",
						reqd: 1,
					},
					{
						fieldname: "existing_customer",
						fieldtype: "Link",
						label: __("Existing Customer (Primary Resident only; leave blank to create a new one)"),
						options: "Customer",
					},
				],
				primary_action_label: __("Onboard"),
				primary_action: (values) => {
					frappe.call({
						method: "estate_ops.portal.onboarding.onboard_resident",
						args: { unit_name: frm.doc.name, ...values },
						freeze: true,
						callback: () => {
							dialog.hide();
							frm.reload_doc();
						},
					});
				},
			});
			dialog.show();
		});

		if (!frm.doc.occupants || !frm.doc.occupants.length) return;

		if (!["Estate Manager", "System Manager"].some((r) => frappe.user.has_role(r))) return;

		frm.add_custom_button(__("Regroup resident"), () => {
			const active = frm.doc.occupants.filter((r) => !r.active_to);
			const dialog = new frappe.ui.Dialog({
				title: __("Regroup resident (move to another unit)"),
				fields: [
					{ fieldname: "row_name", fieldtype: "Select", label: __("Occupant"), reqd: 1,
					  options: active.map((r) => ({ label: `${r.contact} (${r.role})`, value: r.name })) },
					{ fieldname: "to_unit", fieldtype: "Link", options: "Unit", label: __("Move to unit"), reqd: 1 },
					{ fieldname: "role", fieldtype: "Select", label: __("Role in the new unit"), reqd: 1,
					  options: "Primary Resident\nHousehold\nStaff", default: "Household" },
				],
				primary_action_label: __("Regroup"),
				primary_action: (values) => {
					frappe.call({
						method: "estate_ops.portal.regroup.regroup_resident",
						args: { from_unit: frm.doc.name, ...values },
						freeze: true,
						callback: () => { dialog.hide(); frm.reload_doc(); },
					});
				},
			});
			dialog.show();
		});

		frm.add_custom_button(__("Archive / Move Out"), () => {
			const active = frm.doc.occupants.filter((r) => !r.active_to);
			const dialog = new frappe.ui.Dialog({
				title: __("Archive / Move Out"),
				fields: [
					{
						fieldname: "row_name",
						fieldtype: "Select",
						label: __("Occupant"),
						options: active.map((r) => ({ label: `${r.contact} (${r.role})`, value: r.name })),
						reqd: 1,
					},
				],
				primary_action_label: __("Archive"),
				primary_action: (values) => {
					frappe.call({
						method: "estate_ops.portal.archive.archive_occupant",
						args: { unit_name: frm.doc.name, row_name: values.row_name },
						freeze: true,
						callback: () => {
							dialog.hide();
							frm.reload_doc();
						},
					});
				},
			});
			dialog.show();
		});
	},
});


frappe.ui.form.on("Unit Occupant", {
	send_fresh_verification(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		frappe.confirm(
			__("Send a fresh verification message to this person's current number? Any earlier denial or block is cleared."),
			() => {
				frappe.call({
					method: "estate_ops.whatsapp.verification.office_resend_verification",
					args: { unit_occupant: row.name },
					freeze: true,
					callback: () => {
						frappe.show_alert({ message: __("Verification sent"), indicator: "green" });
						frm.reload_doc();
					},
				});
			}
		);
	},
});
