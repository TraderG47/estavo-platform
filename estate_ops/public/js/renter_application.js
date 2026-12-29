// Renter applications: staff review as buttons (take for review, approve or reject) and the logged viewing of ID images (President and Administrator only, the server checks).
frappe.ui.form.on("Renter Application", {
	refresh(frm) {
		if (frm.is_new()) return;
		const call = (method, args) => frappe.call({ method: "estate_ops.rentals.applications." + method, args: Object.assign({ name: frm.doc.name }, args), freeze: true })
			.then((r) => { frm.reload_doc(); return r; });
		const button = (label, fn, group) => frm.add_custom_button(__(label), () => frm.is_dirty() ? frappe.msgprint(__("Save first.")) : fn(), group ? __(group) : undefined);
		const s = frm.doc.status;
		if (s === "Submitted") button("Take for review", () => call("start_review"));
		if (s === "Under review" && frm.doc.owner_approval !== "Awaiting") {
			button("Approve", () => frappe.prompt({ fieldname: "reason", fieldtype: "Small Text", label: __("Reason (needed unless the NIN check matched)") }, (v) => call("decide", { decision: "Approve", reason: v.reason }), __("Approve this applicant")), "Decision");
			button("Reject", () => frappe.prompt({ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 }, (v) => call("decide", { decision: "Reject", reason: v.reason }), __("Reject this applicant")), "Decision");
		}
		if (s === "Under review" && frm.doc.owner_approval === "Awaiting") frm.dashboard.add_comment(__("Waiting for the primary owner's agreement."), "blue", true);
		if (frm.doc.id_images_deleted_on) frm.dashboard.add_comment(__("The ID images were deleted on {0} under the retention rule. The NIN result stays.", [frm.doc.id_images_deleted_on]), "grey", true);
		else if (!["Invited", "Expired"].includes(s)) ["Front", "Back", "Selfie"].forEach((side) => button(side, () => frappe.confirm(
			__("Open the {0} image? This is recorded.", [__(side)]),
			() => window.open(`/api/method/estate_ops.rentals.applications.view_id?application=${encodeURIComponent(frm.doc.name)}&side=${side}`)), "View ID (recorded)"));
	},
});
