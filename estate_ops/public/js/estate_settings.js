// Estate Settings: warn when the missed-payment checks are off. The checks live in their own section (permission
// level 2): a System Manager edits them in the form, an Estate Manager can read them but not change them. A user who
// cannot read the section is sent the switch as empty, which the browser turns into 0, so the warning is only shown to
// a user who can actually read it.
frappe.ui.form.on("Estate Settings", {
	refresh(frm) {
		if (frm.is_new()) return;
		const can_read_checks = frm.perm && frm.perm[2] && frm.perm[2].read;
		if (can_read_checks && frm.doc.reconcile_enabled === 0) {
			frm.dashboard.set_headline_alert(
				__("Missed-payment checks are switched off; payments missed by the webhook will not be recorded automatically."), "red");
		}
	},
});
