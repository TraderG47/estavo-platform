// Internet (NETAVO): the unit form's status panel and manual controls. Shown only where the service is on for the estate.
frappe.ui.form.on("Unit", {
	refresh(frm) {
		if (frm.is_new()) return;
		frappe.call({ method: "estate_ops.netavo.service.unit_panel", args: { unit: frm.doc.name } }).then((r) => {
			const p = r.message || {};
			if (!p.enabled) return;
			const call = (method, args, done) => frappe.call({ method: `estate_ops.netavo.service.${method}`, args, freeze: true }).then((x) => { if (done) done(x.message); frm.reload_doc(); });
			const group = __("Internet");
			if (!p.connected) frm.dashboard.add_comment(__("Internet: Flexsource has not connected this estate to NETAVO yet."), "orange", true);
			if (p.paused) frm.dashboard.add_comment(p.paused, "orange", true);
			if (!p.linked) {
				frm.add_custom_button(__("Link to an internet service"), () => frappe.prompt([
					{ fieldname: "username", fieldtype: "Data", label: __("The resident's internet username") },
					{ fieldname: "ipv4", fieldtype: "Data", label: __("or their IPv4 address") }], (v) => frappe.call({ method: "estate_ops.netavo.service.lookup", args: { unit: frm.doc.name, ...v } }).then((x) => {
					const s = x.message;
					frappe.confirm(__("NETAVO found: {0}, plan {1}, {2}, status {3}. Link this unit to it?", [s.customer_name || "", s.plan || "", s.address || "", s.status || ""]), () => call("link_unit", { unit: frm.doc.name, service_id: s.service_id }));
				}), __("Look up the service")), group);
				return;
			}
			const lines = [[__("Status"), p.effective_status], [__("Why it is off"), p.suspension_reasons || "-"], [__("Plan"), p.plan], [__("Paid until"), p.paid_until || "-"], [__("Online"), p.online ? __("yes") : __("no")], [__("Last seen"), p.last_seen || "-"], [__("Refreshed"), p.last_synced || "-"]];
			frm.add_custom_button(__("Internet status"), () => call("refresh", { unit: frm.doc.name }, (m) => frappe.msgprint({ title: __("Internet"), message: "<table class='table'>" + lines.map((l) => `<tr><td>${l[0]}</td><td>${frappe.utils.escape_html(String(l[1] ?? ""))}</td></tr>`).join("") + "</table>" })), group);
			if (p.active_hold) {
				frm.add_custom_button(__("Release ESTAVO's hold"), () => frappe.prompt({ fieldname: "note", fieldtype: "Small Text", label: __("Why"), reqd: 1 }, (v) => call("release_hold", { name: p.active_hold.name, note: v.note }), __("Release the hold")), group);
			} else if (!p.paused) {
				frm.add_custom_button(__("Place a hold"), () => frappe.prompt([
					{ fieldname: "hold_type", fieldtype: "Select", label: __("Type"), options: p.can_terminate ? ["pause", "suspend", "terminate"] : ["pause", "suspend"], reqd: 1, default: "pause" },
					{ fieldname: "mode", fieldtype: "Select", label: __("Mode"), options: ["walled_garden", "full_suspend", "reduced_speed"], reqd: 1 },
					{ fieldname: "reason_code", fieldtype: "Select", label: __("Reason code"), options: ["estate_dues_unpaid", "estate_fine_unpaid", "estate_access_hold", "vacated", "owner_request", "community_request", "security", "maintenance", "legal", "customer_request", "other"], reqd: 1 },
					{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason (at least 10 characters)"), reqd: 1 },
					{ fieldname: "attachment", fieldtype: "Attach", label: __("Attachment (needed for legal, security and terminate)") }],
					(v) => frappe.call({ method: "estate_ops.netavo.service.place_hold", args: { unit: frm.doc.name, ...v, dry_run: 1 } }).then((x) => frappe.confirm(
						__("NETAVO would: {0}. Place the hold?", [x.message.network_action || ""]), () => call("place_hold", { unit: frm.doc.name, ...v, dry_run: 0 }))), __("Place a hold (a preview comes first)")), group);
			}
		});
	},
});
