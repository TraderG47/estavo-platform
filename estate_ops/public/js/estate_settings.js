// Estate Settings: warn when the missed-payment checks are off. The checks live in their own section (permission
// level 2): a System Manager edits them in the form, an Estate Administrator can read them but not change them. A user who
// cannot read the section is sent the switch as empty, which the browser turns into 0, so the warning is only shown to
// a user who can actually read it.
frappe.ui.form.on("Estate Settings", {
	refresh(frm) {
		estavo_services(frm);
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

// Services & modules (spec 8.1): a service the site's subscription does not include is not shown at all. Switching
// access codes off while codes are active goes through a confirmation that names how many will be expired.
function estavo_services(frm) {
	const services = (frm.doc.__onload || {}).services || {};
	let shown = 0;
	Object.values(services).forEach((s) => {
		frm.toggle_display(s.field, !!s.entitled);
		if (s.entitled) shown += 1;
	});
	frm.toggle_display("services_section", shown > 0);
	const codes = services.access_codes;
	if (frm.is_new() || !codes || !codes.entitled || !frm.doc.service_access_codes) return;
	frm.add_custom_button(__("Switch off access codes"), () => {
		frappe.db.count("Access Code", { filters: { company: frm.doc.name, status: "Active" } }).then((count) => {
			frappe.confirm(
				__("{0} access codes are active. Switching access codes off expires them (they are kept, with the reason recorded) and hides the gate, guard keys and codes everywhere. Continue?", [count]),
				() => frappe.call({
					method: "estate_ops.services.switch_off_access_codes",
					args: { company: frm.doc.name, confirm: count },
					freeze: true,
					callback() { frm.reload_doc(); },
				}),
			);
		});
	}, __("Services"));
}
