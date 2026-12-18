// Estate Settings: warn when the missed-payment checks are off. The checks live in their own section (permission
// level 2): a System Manager edits them in the form, an Estate Administrator can read them but not change them. A user who
// cannot read the section is sent the switch as empty, which the browser turns into 0, so the warning is only shown to
// a user who can actually read it.
frappe.ui.form.on("Estate Settings", {
	refresh(frm) {
		if (frm.is_new()) return;
		const can_read_checks = frm.perm && frm.perm[2] && frm.perm[2].read;
		frappe.call({
			method: "estate_ops.estate_ops.doctype.estate_settings.estate_settings.missing_templates",
			args: { company: frm.doc.name },
			callback(r) {
				const rows = r.message || [];
				if (!rows.length) return;
				frm.dashboard.add_comment(
					__("These messages are NOT sent: no WhatsApp template is set for them ({0}). Each one is logged as Skipped, with this reason.",
						[rows.map((x) => frappe.utils.escape_html(x.label)).join(", ")]), "yellow", true);
			},
		});
		if (can_read_checks && frm.doc.reconcile_enabled === 0) {
			frm.dashboard.set_headline_alert(
				__("Missed-payment checks are switched off; payments missed by the webhook will not be recorded automatically."), "red");
		}
	},
});
