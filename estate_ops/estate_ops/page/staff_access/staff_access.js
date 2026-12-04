// Staff access for the Estate President. Every rule is enforced on the server (portal/staff_access.py).
frappe.pages["staff-access"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Staff access"), single_column: true });
	const body = $('<div class="frappe-card" style="padding: 15px"></div>').appendTo(page.body);
	const api = "estate_ops.portal.staff_access.";
	const esc = (v) => frappe.utils.escape_html(v || "");

	function act(title, method, args, fields) {
		frappe.prompt(
			(fields || []).concat([{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 }]),
			(values) =>
				frappe.call({ method: api + method, args: { ...args, ...values }, freeze: true }).then(() => {
					frappe.show_alert({ message: __("Done"), indicator: "green" });
					load();
				}),
			title
		);
	}

	function load() {
		frappe.call(api + "list_staff").then(({ message }) => {
			body.empty();
			if (!message.staff.length) return body.append(`<p class="text-muted">${__("No staff accounts you can change.")}</p>`);
			const table = $(`<table class="table table-bordered"><thead><tr><th>${__("Name")}</th><th>${__("Estate roles")}</th><th>${__("Status")}</th><th></th></tr></thead><tbody></tbody></table>`).appendTo(body);
			message.staff.forEach((s) => {
				const row = $(`<tr><td>${esc(s.full_name)}<br><span class="text-muted">${esc(s.user)}</span></td><td>${esc(s.roles.join(", "))}</td><td>${s.enabled ? __("Enabled") : __("Disabled")}</td><td></td></tr>`);
				const cell = row.find("td").last();
				const button = (label, run) => $(`<button class="btn btn-default btn-xs" style="margin: 2px">${label}</button>`).appendTo(cell).on("click", run);
				if (s.roles.length) {
					button(__("Revoke staff access"), () => act(__("Revoke staff access for {0}", [s.full_name]), "revoke_access", { user: s.user }));
					button(__("Remove a role"), () => act(__("Remove a role"), "remove_role", { user: s.user }, [{ fieldname: "role", fieldtype: "Select", label: __("Role"), options: s.roles.join("\n"), reqd: 1 }]));
				}
				button(__("Grant a role"), () =>
					act(__("Grant a role"), "grant_role", { user: s.user }, [
						{ fieldname: "role", fieldtype: "Select", label: __("Role"), options: message.roles.filter((r) => !s.roles.includes(r)).join("\n"), reqd: 1 },
						{ fieldname: "expires_on", fieldtype: "Date", label: __("Expires on"), depends_on: 'eval:doc.role=="Estate Auditor"' },
					])
				);
				table.find("tbody").append(row);
			});
		});
	}

	page.set_secondary_action(__("Refresh"), load);
	load();
};
