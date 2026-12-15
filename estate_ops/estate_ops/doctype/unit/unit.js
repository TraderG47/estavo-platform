// Move-out, access hold and arrival grace: which actions appear follows the Resident lifecycle switches (the server
// enforces them too).
function lifecycle_actions(frm, active_rows) {
	frappe.call({ method: "estate_ops.portal.moveout.unit_state", args: { unit_name: frm.doc.name } }).then(({ message: state }) => {
		if (!state) return;
		if (!state.owner.name) { if (state.owner.expected) frm.dashboard.add_indicator(__("No billable owner"), "orange"); }
		else frm.dashboard.add_indicator(state.owner.from_building ? __("Owner: {0} (owns the building)", [state.owner.name]) : __("Owner: {0}", [state.owner.name]), "green");
		if (state.arrival_grace) frm.dashboard.add_indicator(__("Arrival grace: nothing is billed to the household for this month"), "blue");
		if (state.hold) frm.dashboard.add_indicator(__("Access hold: {0} ({1})", [state.hold.status, state.hold.name]), "orange");
		state.requests.forEach((r) => {
			frm.dashboard.add_indicator(__("Move-out {0}: {1}, {2}", [r.name, r.person, r.status]), "red");
			frm.add_custom_button(r.name, () => frappe.set_route("Form", "Move Out Request", r.name), __("Move-outs"));
		});
		const rows = active_rows();
		const options = rows.map((r) => ({ label: `${r.contact} (${r.role})`, value: r.name }));
		const ask = (title, fields, label, method, args, done) => {
			const dialog = new frappe.ui.Dialog({
				title, fields, primary_action_label: label,
				primary_action: (values) => frappe.call({ method, args: { ...args, ...values }, freeze: true,
					callback: ({ message }) => { dialog.hide(); done ? done(message) : frm.reload_doc(); } }),
			});
			dialog.show();
		};
		if (state.two_step && rows.length) {
			frm.add_custom_button(__("Initiate Move Out"), () => ask(__("Initiate Move Out"), [
				{ fieldname: "row_name", fieldtype: "Select", label: __("Who is moving out (the Primary Resident means the whole household)"), reqd: 1, options },
				{ fieldname: "expected_date", fieldtype: "Date", label: __("Expected move-out date (last day in the estate)"), reqd: 1 },
			], __("Initiate"), "estate_ops.portal.moveout.initiate", { unit_name: frm.doc.name },
				(message) => frappe.set_route("Form", "Move Out Request", message.name)), __("Actions"));
		} else if (!state.two_step && rows.length) {
			frm.add_custom_button(__("Archive / Move Out"), () => ask(__("Archive / Move Out"),
				[{ fieldname: "row_name", fieldtype: "Select", label: __("Occupant"), reqd: 1, options }],
				__("Archive"), "estate_ops.portal.archive.archive_occupant", { unit_name: frm.doc.name }), __("Actions"));
		}
		const managers = ["Estate Manager", "Estate President", "System Manager"].some((r) => frappe.user.has_role(r));
		if (managers && (state.short_let || frm.doc.is_short_let)) {
			const on = !frm.doc.is_short_let;
			frm.add_custom_button(on ? __("Declare short-let") : __("End short-let"), () => frappe.confirm(
				on ? __("Declare this unit a short-let? Its Primary Resident gets special-code rights.") : __("End the short-let?"),
				() => frappe.call({ method: "estate_ops.portal.shortlet.set_short_let", args: { unit_name: frm.doc.name, value: on ? 1 : 0 },
					freeze: true, callback: () => frm.reload_doc() })), __("Actions"));
		}
		if (managers && state.ownership) {
			frm.add_custom_button(__("Allow change of ownership"), () => frappe.confirm(
				__("Let the owner submit a change of ownership for this unit?"),
				() => frappe.call({ method: "estate_ops.portal.ownership.allow", args: { unit_name: frm.doc.name },
					freeze: true, callback: () => frm.reload_doc() })), __("Actions"));
		}
		if (!state.access_hold) return;
		if (!state.hold || state.hold.status !== "Active") {
			frm.add_custom_button(__("Place access hold"), () => ask(__("Place access hold"), [
				{ fieldname: "hold_reason", fieldtype: "Select", label: __("Reason"), reqd: 1, options: "Community request\nEstate request\nOther" },
				{ fieldname: "requested_by", fieldtype: "Data", label: __("Requested by"), reqd: 1 },
				{ fieldname: "request_date", fieldtype: "Date", label: __("Request date"), reqd: 1, default: frappe.datetime.get_today() },
				{ fieldname: "note", fieldtype: "Small Text", label: __("Note") },
			], __("Place hold"), "estate_ops.access.hold.place", { unit: frm.doc.name }), __("Actions"));
		} else {
			frm.add_custom_button(__("Lift access hold"), () => ask(__("Lift access hold"),
				[{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 }],
				__("Lift"), "estate_ops.access.hold.lift", { unit: frm.doc.name },
				(message) => { if (message.message) frappe.msgprint(message.message); frm.reload_doc(); }), __("Actions"));
		}
	});
}


frappe.ui.form.on("Unit", {
	refresh(frm) {
		if (frm.is_new()) return;
		if (!["Estate Office", "Estate Manager", "Estate President", "System Manager"].some((r) => frappe.user.has_role(r))) return;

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

		if (!frm.doc.occupants || !frm.doc.occupants.length) {
			if (["Estate Manager", "Estate President", "System Manager"].some((r) => frappe.user.has_role(r))) lifecycle_actions(frm, () => []);
			return;
		}

		const active_rows = () => frm.doc.occupants.filter((r) => !r.active_to || r.active_to >= frappe.datetime.get_today());
		const label = (r) => `${r.contact} (${r.role})`;
		const deputy = active_rows().find((r) => r.role === "Deputy");
		if (!deputy) {
			frm.add_custom_button(__("Appoint Deputy"), () => {
				const members = active_rows().filter((r) => ["Household", "Staff"].includes(r.role) && r.whatsapp_verified);
				if (!members.length) return frappe.msgprint(__("There is no verified Household or Staff member to appoint."));
				const dialog = new frappe.ui.Dialog({
					title: __("Appoint Deputy"),
					fields: [{ fieldname: "row_name", fieldtype: "Select", label: __("Member"), reqd: 1,
						options: members.map((r) => ({ label: label(r), value: r.name })) }],
					primary_action_label: __("Appoint"),
					primary_action: (values) => frappe.call({
						method: "estate_ops.access.deputy.appoint_from_desk",
						args: { unit: frm.doc.name, row_name: values.row_name },
						freeze: true, callback: () => { dialog.hide(); frm.reload_doc(); },
					}),
				});
				dialog.show();
			}, __("Deputy"));
		} else {
			frm.add_custom_button(__("Remove Deputy"), () => frappe.confirm(
				__("End {0} as Deputy? They become Household.", [label(deputy)]),
				() => frappe.call({ method: "estate_ops.access.deputy.remove_from_desk", args: { unit: frm.doc.name },
					freeze: true, callback: () => frm.reload_doc() })
			), __("Deputy"));
		}

		if (!["Estate Manager", "Estate President", "System Manager"].some((r) => frappe.user.has_role(r))) return;

		frm.add_custom_button(__("Change Primary Resident"), () => {
			const members = active_rows().filter((r) => r.role !== "Primary Resident" && r.whatsapp_verified);
			if (!members.length) return frappe.msgprint(__("There is no verified household member to make Primary Resident."));
			const dialog = new frappe.ui.Dialog({
				title: __("Change Primary Resident"),
				fields: [
					{ fieldtype: "HTML", options: `<p class="text-muted">${__("The former Primary Resident becomes Deputy (not moved out). Any current Deputy becomes Household. The account, invoices, balance and credit stay as they are.")}</p>` },
					{ fieldname: "row_name", fieldtype: "Select", label: __("New Primary Resident"), reqd: 1,
						options: members.map((r) => ({ label: label(r), value: r.name })) },
					{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
				],
				primary_action_label: __("Change"),
				primary_action: (values) => frappe.call({
					method: "estate_ops.access.deputy.change_primary_resident",
					args: { unit: frm.doc.name, ...values },
					freeze: true, callback: () => { dialog.hide(); frm.reload_doc(); },
				}),
			});
			dialog.show();
		});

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

		lifecycle_actions(frm, active_rows);
	},
});


frappe.ui.form.on("Unit Occupant", {
	unblock_number(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		frappe.confirm(
			__("Lift the block on this person's number? Nothing is sent: they get the confirmation prompt when they next message the estate."),
			() => {
				frappe.call({
					method: "estate_ops.whatsapp.verification.office_unblock_number",
					args: { unit_occupant: row.name },
					freeze: true,
					callback: () => {
						frappe.show_alert({ message: __("Number unblocked"), indicator: "green" });
						frm.reload_doc();
					},
				});
			}
		);
	},
});
