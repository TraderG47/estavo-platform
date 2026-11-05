frappe.ui.form.on("Access Code", {
	refresh(frm) {
		if (!frm.is_new() && frm.doc.status === "Active") {
			frm.add_custom_button(__("Cancel code"), () => {
				frappe.prompt(
					{ fieldname: "reason", fieldtype: "Data", label: __("Reason"), default: "Cancelled by staff" },
					(v) => {
						frappe.call({
							method: "estate_ops.access.service.cancel_code_as_staff",
							args: { name: frm.doc.name, reason: v.reason },
							callback: () => frm.reload_doc(),
						});
					},
					__("Cancel this access code?")
				);
			});
		}
	},
});
