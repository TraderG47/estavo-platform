// Notices: banners are published; announcements are previewed, approved, scheduled, withdrawn and tracked from here.
frappe.ui.form.on("Estate Notice", {
	refresh(frm) {
		if (frm.is_new()) return;
		const approver = ["Estate Manager", "Estate President", "System Manager"].some((r) => frappe.user.has_role(r));
		const writer = approver || frappe.user.has_role("Estate Office");
		const run = (method, args) => frappe.call({ method: "estate_ops.announcements.service." + method, args: Object.assign({ name: frm.doc.name }, args), freeze: true })
			.then((r) => { frm.reload_doc(); return r; });
		const button = (label, fn) => frm.add_custom_button(__(label), () => frm.is_dirty() ? frappe.msgprint(__("Save first.")) : fn());
		const s = frm.doc.status;
		if (frm.doc.type === "Banner") {
			if (approver && s === "Draft") button("Publish", () => run("publish_banner"));
			if (approver && s === "Published") button("Unpublish", () => run("unpublish_banner"));
			return;
		}
		if (writer && !["Sent", "Cancelled"].includes(s)) button("Preview audience", () => run("preview").then((r) => {
			const esc = frappe.utils.escape_html;
			const rows = r.message.people.map((p) => `<tr><td>${esc(p.name || "")}</td><td>${esc(p.unit || "")}</td><td>${esc(p.role || "")}</td><td>${esc(p.reachable)}</td></tr>`).join("");
			frappe.msgprint({ title: __("{0} people, {1} reachable by WhatsApp", [r.message.count, r.message.reachable]), message: `<table class="table table-sm"><tbody>${rows}</tbody></table>`, wide: true });
		}));
		if (writer && s === "Draft") button("Submit / schedule", () => run("submit"));
		if (approver && s === "Pending approval") button("Approve", () => run("approve"));
		// the server decides who may cancel, withdraw and remind
		if (writer && ["Draft", "Pending approval", "Scheduled"].includes(s)) button("Cancel announcement", () => frappe.confirm(__("Cancel this announcement?"), () => run("cancel")));
		if (writer && ["Sending", "Sent"].includes(s) && !frm.doc.withdrawn_on) button("Withdraw", () => frappe.prompt({ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 }, (v) => run("withdraw", { reason: v.reason })));
		if (["Sending", "Sent"].includes(s)) {
			frappe.call({ method: "estate_ops.announcements.service.tracker", args: { name: frm.doc.name } }).then((r) => {
				const c = r.message, pct = (n) => c.recipients ? ` (${Math.round(100 * n / c.recipients)}%)` : "";
				frm.dashboard.add_comment(__("Recipients {0}, reachable {1}, delivered {2}, opened {3}, acknowledged {4}, failed {5}", [c.recipients, c.reachable + pct(c.reachable), c.delivered + pct(c.delivered), c.opened + pct(c.opened), c.acknowledged + pct(c.acknowledged), c.failed]), "blue", true);
			});
			if (writer) {
				button("Not yet opened", () => window.open(`/api/method/estate_ops.announcements.service.export_not_opened?name=${encodeURIComponent(frm.doc.name)}`));
				if (s === "Sent" && !frm.doc.manual_reminder_on && !frm.doc.withdrawn_on) button("Send reminder now", () => frappe.confirm(__("Send one reminder to those who have not opened it?"), () => run("send_reminder")));
			}
		}
	},
});
