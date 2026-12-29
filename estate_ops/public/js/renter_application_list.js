// The Invite a renter button: the one way staff start a registration (the link goes to the renter by e-mail, never back here).
frappe.listview_settings["Renter Application"] = {
	onload(list) {
		list.page.add_inner_button(__("Invite a renter"), () => {
			const d = new frappe.ui.Dialog({
				title: __("Invite a renter to register"),
				fields: [
					{ fieldname: "unit", fieldtype: "Link", options: "Unit", label: __("Unit"), reqd: 1, get_query: () => ({ filters: { lettable: 1 } }) },
					{ fieldname: "invitee_name", fieldtype: "Data", label: __("Their name"), reqd: 1 },
					{ fieldname: "email", fieldtype: "Data", options: "Email", label: __("Their e-mail address"), reqd: 1, description: __("The registration link is sent here and works for 7 days.") },
				],
				primary_action_label: __("Send the invitation"),
				primary_action(v) {
					frappe.call({ method: "estate_ops.rentals.applications.invite", args: { unit: v.unit, invitee_name: v.invitee_name, channel: "Email", email: v.email }, freeze: true })
						.then(() => { d.hide(); frappe.show_alert({ message: __("Invitation sent."), indicator: "green" }); list.refresh(); });
				},
			});
			d.show();
		});
	},
};
