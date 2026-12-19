// Former Resident archive / purge (System Manager only). Two steps on the server:
// export + verify first, then anonymise. This dialog shows what will happen and
// asks for a typed confirmation.
frappe.ui.form.on("Contact", {
	refresh(frm) {
		const office = ["Estate Office", "Estate Administrator", "System Manager"];
		if (!frm.is_new() && frm.doc.verification_denied_on && office.some((r) => frappe.user.has_role(r))) {
			frm.add_custom_button(__("Unblock WhatsApp number"), () => {
				frappe.call({
					method: "estate_ops.whatsapp.verification.office_unblock_number",
					args: { contact: frm.doc.name },
					callback: () => { frappe.show_alert({ message: __("Number unblocked. Nothing was sent."), indicator: "green" }); frm.reload_doc(); },
				});
			});
		}
		if (frm.is_new() || !["Estate Administrator", "System Manager"].some((r) => frappe.user.has_role(r))) return;
		if (frm.doc.estate_resident_status !== "Former Resident" || frm.doc.estate_anonymised) return;

		frm.add_custom_button(__("Archive / Purge (Former Resident)"), () => {
			frappe.call({
				method: "estate_ops.retention.archive.preview",
				args: { contact: frm.doc.name },
				callback: (r) => {
					const p = r.message;
					const lines = (obj) => Object.entries(obj).map(([k, v]) => `<li>${k.replace(/_/g, " ")}: <b>${v}</b></li>`).join("");
					const d = new frappe.ui.Dialog({
						title: __("Archive then purge {0}", [frm.doc.name]),
						fields: [
							{ fieldtype: "HTML", fieldname: "what", options:
								`<p><b>Step 1, export first:</b> an encrypted export of all of these is written to R2 under <code>archive/former-residents/</code> and verified:</p><ul>${lines(p.will_export_and_anonymise)}</ul>
								 <p><b>Step 2, then flush:</b> personal data is anonymised everywhere ("Former Resident #ID"; phone, email, address and message content cleared).</p>
								 <p>Deleted:</p><ul>${lines(p.will_delete)}</ul>
								 <p>Anonymised but kept (so the books still balance):</p><ul>${lines(p.will_anonymise_but_keep)}</ul>
								 ${p.customer_shared_with_current_residents ? "<p><i>The Customer is shared with current residents, so it is left alone.</i></p>" : ""}
								 <p class="text-danger">This cannot be undone. Type <code>${frappe.utils.escape_html(p.confirm_with)}</code> to confirm.</p>` },
							{ fieldtype: "Data", fieldname: "confirm", label: __("Typed confirmation"), reqd: 1 },
						],
						primary_action_label: __("Export, then purge"),
						primary_action: (v) => {
							frappe.call({
								method: "estate_ops.retention.archive.archive_purge",
								args: { contact: frm.doc.name, confirm: v.confirm, token: p.token },
								freeze: true,
								freeze_message: __("Exporting and verifying, then anonymising..."),
								callback: (res) => { d.hide(); frappe.msgprint(__("Done: {0}", [res.message.label])); frappe.set_route("List", "Contact"); },
							});
						},
					});
					d.show();
				},
			});
		});
	},
});
