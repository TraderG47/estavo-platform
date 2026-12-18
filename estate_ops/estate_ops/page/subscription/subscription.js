// The read-only Subscription page (spec 9 and 10): the ESTAVO licence as it stands. Nothing here can be changed;
// renewal is done by Flexsource.
frappe.pages["subscription"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Subscription"), single_column: true });
	const $body = $('<div class="estavo-subscription" style="max-width:720px"></div>').appendTo(page.main);
	const fmt = (d) => (d ? frappe.datetime.str_to_user(d) : "—");
	const LABELS = { active: "Active", warning: "Active, renewal due", cutoff: "Active, online payment closed",
		grace: "Expired, in grace period", hold: "On hold" };
	const MODES = { demo: "Demo", term: "Term", perpetual: "Perpetual" };
	frappe.call("estate_ops.licensing.api.get_status").then((r) => {
		const s = r.message || {};
		const rows = [
			["Status", s.valid ? LABELS[s.status] || s.status : "Licence problem: Flexsource has been alerted"],
			["Licence", MODES[s.mode] || "—"],
			["Start", fmt(s.start)],
			["Expiry", s.mode === "perpetual" ? "Never" : fmt(s.expiry)],
			["Online payment closes", s.mode === "perpetual" ? "—" : fmt(s.cutoff_on)],
			["Grace", s.grace_weeks ? s.grace_weeks + (s.grace_weeks === 1 ? " week" : " weeks") : "—"],
			["On hold from", s.mode === "perpetual" ? "—" : fmt(s.hold_from)],
			["Online payment", s.payments_open ? "Open" : "Closed"],
		];
		const esc = frappe.utils.escape_html;
		let html = s.banner ? `<div class="alert alert-warning">${esc(s.banner)}</div>` : "";
		html += '<table class="table table-bordered"><tbody>' +
			rows.map(([k, v]) => `<tr><th style="width:40%">${esc(__(k))}</th><td>${esc(String(v))}</td></tr>`).join("") +
			"</tbody></table>";
		html += `<p class="text-muted">${esc(__("Services"))}: ${s.features && s.features.length ? s.features.map(esc).join(", ") : esc(__("as set up for this estate"))}.</p>`;
		html += `<p class="text-muted">${esc(__("The licence is managed by Flexsource. Contact Flexsource for ESTAVO renewal."))}</p>`;
		$body.html(html);
	});
};
