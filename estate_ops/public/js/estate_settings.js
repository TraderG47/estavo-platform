// Estate Settings: warn when the missed-payment checks are off, and let an Estate Manager (who may read but not
// edit the rest of this form) change the four check switches through a dialog.
frappe.ui.form.on("Estate Settings", {
	refresh(frm) {
		if (frm.is_new()) return;
		if (frm.doc.reconcile_enabled === 0) {
			frm.dashboard.set_headline_alert(
				__("Missed-payment checks are switched off; payments missed by the webhook will not be recorded automatically."), "red");
		}
		const can_edit_form = frappe.user.has_role("System Manager");
		if (!can_edit_form && frappe.user.has_role("Estate Manager")) {
			frm.add_custom_button(__("Change missed-payment checks"), () => {
				const d = new frappe.ui.Dialog({
					title: __("Missed-payment checks"),
					fields: [
						{ fieldtype: "Check", fieldname: "reconcile_enabled", label: __("Missed-payment checks on"), default: frm.doc.reconcile_enabled },
						{ fieldtype: "Int", fieldname: "reconcile_interval_minutes", label: __("Check every (minutes, 5 to 1440)"), default: frm.doc.reconcile_interval_minutes || 10 },
						{ fieldtype: "Check", fieldname: "reconcile_on_startup_and_deploy", label: __("Also check straight after a restart or deploy"), default: frm.doc.reconcile_on_startup_and_deploy },
						{ fieldtype: "Check", fieldname: "reconcile_before_suspension_run", label: __("Also check just before the 1st-of-month suspension run"), default: frm.doc.reconcile_before_suspension_run },
					],
					primary_action_label: __("Save"),
					primary_action(values) {
						frappe.call({
							method: "estate_ops.payments.jobs.update_reconcile_settings",
							args: Object.assign({ company: frm.doc.name }, values),
							callback: () => { d.hide(); frm.reload_doc(); },
						});
					},
				});
				d.show();
			});
		}
	},
});
