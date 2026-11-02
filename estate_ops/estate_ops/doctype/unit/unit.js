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
						options: "Owner\nTenant\nHousehold\nStaff",
						default: "Household",
						reqd: 1,
					},
					{
						fieldname: "existing_customer",
						fieldtype: "Link",
						label: __("Existing Customer (leave blank to create a new one)"),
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
