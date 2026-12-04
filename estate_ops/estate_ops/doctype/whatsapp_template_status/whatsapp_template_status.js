frappe.ui.form.on("WhatsApp Template Status", {
	refresh(frm) {
		if (frm.is_new()) return;
		const api = "estate_ops.whatsapp.template_api.";
		const allowed = frappe.user.has_role("Estate Manager") || frappe.user.has_role("Estate President") || frappe.user.has_role("System Manager");
		if (!allowed) return;
		frm.add_custom_button(__("Refresh from Meta"), () => {
			frappe.call({ method: api + "refresh_statuses", freeze: true }).then(() => frm.reload_doc());
		});
		frm.add_custom_button(__("Submit new version"), () => {
			frappe.confirm(
				__("Submit a new version of this template to Meta (use after a rejection)? The wording is the one in the code and docs."),
				() => frappe.call({
					method: api + "submit_new_version",
					args: { docname: frm.doc.name },
					freeze: true,
				}).then((r) => {
					const out = r.message || {};
					frappe.show_alert({ message: __("{0}: {1}", [out.template_name, out.status]), indicator: "blue" });
					if (out.template_name) frappe.set_route("Form", "WhatsApp Template Status", out.template_name);
				})
			);
		});
	},
});
