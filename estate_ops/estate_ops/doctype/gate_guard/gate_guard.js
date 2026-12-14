// The estate office's actions on a guard (browser addendum §3.3, §3.10, §3.11). The server checks every one.
frappe.ui.form.on("Gate Guard", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.status === "Former guard") return;
		const api = "estate_ops.access.guard_admin.";
		const run = (method, args) => frappe.call({ method: api + method, args: Object.assign({ guard: frm.doc.name }, args), freeze: true });
		const withReason = (label, method) => frm.add_custom_button(__(label), () => {
			frappe.prompt({ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 }, (values) => {
				run(method, { reason: values.reason }).then(() => { frappe.show_alert(__("Done")); frm.reload_doc(); });
			}, __(label));
		});
		const showKey = () => run("show_key").then((r) => {
			const d = new frappe.ui.Dialog({ title: __("Scan this with the gate phone") });
			$(d.body).append($("<img>", { src: r.message.image, css: { width: "100%" } }));
			d.show();
		});
		const sendKey = () => run("send_key").then((r) => {
			if (r.message.sent) return frappe.show_alert(__("Key sent"));
			frappe.confirm(__("This guard has not messaged the estate in the last 24 hours, so a key cannot be sent. Show a key on screen for them to scan instead?"), showKey);
		});

		if (frm.doc.status === "Disabled") withReason("Re-enable", "enable");
		withReason("Remove (delist)", "delist");
		if (frm.doc.status !== "Active") return;
		withReason("Disable", "disable");
		frappe.call({ method: api + "guard_status", args: { guard: frm.doc.name } }).then((r) => {
			const s = r.message;
			const when = (v) => frappe.datetime.str_to_user(v);
			const parts = [s.on_duty_until ? __("On duty until {0}", [when(s.on_duty_until)]) : __("Not on duty"),
				s.key_valid_until ? __("Unused key valid until {0}", [when(s.key_valid_until)]) : null, __("Keys left today: {0}", [s.keys_left])];
			frm.dashboard.set_headline(parts.filter(Boolean).join(" · "));
			if (s.on_duty_until) withReason("End session", "end_session");
			if (s.key_valid_until) withReason("Cancel key", "cancel_key");
			withReason("Reset key limit", "reset_key_limit");
			if (s.switch_on) {
				frm.add_custom_button(__("Send gate key"), sendKey);
				frm.add_custom_button(__("Show key once"), showKey);
			}
		});
	},
});
