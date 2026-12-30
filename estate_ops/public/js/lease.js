// Leases: the actions the server already has (activate, change terms, renew, dispute) as buttons. The server decides who may; a refused call shows its message.
frappe.ui.form.on("Lease", {
	refresh(frm) {
		if (frm.is_new()) return;
		const call = (method, args) => frappe.call({ method: "estate_ops.rentals.leases." + method, args: Object.assign({ name: frm.doc.name }, args), freeze: true })
			.then((r) => { frm.reload_doc(); return r; });
		const button = (label, fn, group) => frm.add_custom_button(__(label), () => frm.is_dirty() ? frappe.msgprint(__("Save first.")) : fn(), group ? __(group) : undefined);
		const s = frm.doc.status;
		if (s !== "Draft") frm.add_custom_button(__("Rent schedule"), () => frappe.set_route("List", "Rent Schedule", { lease: frm.doc.name }));
		if (s === "Draft") {
			button("Activate", () => frappe.confirm(__("Activate this lease? Its dates and rent can then change only with a reason."), () => call("activate")));
			return;
		}
		frm.add_custom_button(__("Rent history"), () => frappe.call({ method: "estate_ops.rentals.reviews.rent_history", args: { lease: frm.doc.name } }).then((r) => frappe.msgprint({
			title: __("Rent history"), message: "<table class='table'>" + r.message.map((h) => `<tr><td>${h.from}</td><td>${format_currency(h.rent, "NGN")}</td><td>${h.review ? `<a href="/app/rent-review/${h.review}">${h.review}</a> (${h.status})` : __("the lease")}</td></tr>`).join("") + "</table>" })));
		frm.add_custom_button(__("Rent reviews"), () => frappe.set_route("List", "Rent Review", { lease: frm.doc.name }));
		if (["Renewed", "Ended"].includes(s)) return;
		button("Record the move-out", () => frappe.prompt([
			{ fieldname: "move_out_date", fieldtype: "Date", label: __("Moved out on"), reqd: 1, default: frappe.datetime.get_today() },
			{ fieldname: "condition_notes", fieldtype: "Text", label: __("Condition of the unit") },
			{ fieldname: "keys_returned", fieldtype: "Check", label: __("Keys returned") },
			{ fieldname: "keys_note", fieldtype: "Small Text", label: __("Keys note") },
		], (v) => frappe.call({ method: "estate_ops.rentals.moveout.record", args: Object.assign({ lease: frm.doc.name }, v) }).then((r) => frappe.set_route("Form", "Lease Move Out", r.message)), __("Record the move-out")), "Actions");
		if (["Active", "Expiring"].includes(s)) {
			button("Give notice to quit", () => frappe.prompt([
				{ fieldname: "quit_date", fieldtype: "Date", label: __("The renter must have left by (blank: the earliest the notice period allows)") },
				{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
			], (v) => frappe.call({ method: "estate_ops.rentals.quits.create", args: Object.assign({ lease: frm.doc.name }, v) }).then((r) => {
				if (r.message.warning) frappe.msgprint({ title: __("Shorter than the notice period"), message: r.message.warning, indicator: "orange" });
				frappe.set_route("Form", "Quit Notice", r.message.name);
			}), __("Notice to quit")), "Actions");
			button("Record the renter's notice to quit", () => frappe.prompt([
				{ fieldname: "quit_date", fieldtype: "Date", label: __("They will leave on"), reqd: 1 },
				{ fieldname: "received_on", fieldtype: "Date", label: __("Notice received on"), reqd: 1, default: frappe.datetime.get_today() },
				{ fieldname: "reason", fieldtype: "Small Text", label: __("Their reason (optional)") },
			], (v) => frappe.call({ method: "estate_ops.rentals.quits.record_renter_notice", args: Object.assign({ lease: frm.doc.name }, v) }).then((r) => {
				if (r.message.warning) frappe.msgprint({ title: __("Shorter than the notice period"), message: r.message.warning, indicator: "orange" });
				frappe.set_route("Form", "Quit Notice", r.message.name);
			}), __("Renter's notice")), "Actions");
		}
		button("Offer a renewal", () => frappe.prompt([
			{ fieldname: "end_date", fieldtype: "Date", label: __("New term ends"), reqd: 1 },
			{ fieldname: "start_date", fieldtype: "Date", label: __("New term starts (blank: the day after this lease ends)") },
			{ fieldname: "rent_amount", fieldtype: "Currency", label: __("Rent (blank: the rent now)") },
			{ fieldname: "note", fieldtype: "Small Text", label: __("Note to the renter") },
		], (v) => frappe.call({ method: "estate_ops.rentals.offers.create", args: Object.assign({ lease: frm.doc.name }, v) }).then((r) => frappe.set_route("Form", "Renewal Offer", r.message)), __("Offer a renewal")), "Actions");
		button("Propose a rent change", () => frappe.prompt([
			{ fieldname: "new_rent", fieldtype: "Currency", label: __("New rent (or give a percentage below)") },
			{ fieldname: "percent", fieldtype: "Percent", label: __("Percentage change") },
			{ fieldname: "effective_date", fieldtype: "Date", label: __("Takes effect on (blank: the first date that fits)") },
			{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
		], (v) => frappe.call({ method: "estate_ops.rentals.reviews.create", args: Object.assign({ lease: frm.doc.name }, v) }).then((r) => frappe.set_route("Form", "Rent Review", r.message)), __("Propose a rent change")), "Actions");
		button("Change terms", () => frappe.prompt([
			{ fieldname: "field", fieldtype: "Select", label: __("What changes"), options: ["start_date", "end_date", "rent_frequency"], reqd: 1 },
			{ fieldname: "value", fieldtype: "Data", label: __("New value (a date as YYYY-MM-DD, or the frequency)"), reqd: 1 },
			{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
		], (v) => call("change_terms", v), __("Change terms")), "Actions");
		button("Renew", () => frappe.prompt([
			{ fieldname: "start_date", fieldtype: "Date", label: __("New start date"), reqd: 1, default: frappe.datetime.add_days(frm.doc.end_date, 1) },
			{ fieldname: "end_date", fieldtype: "Date", label: __("New end date"), reqd: 1 },
			{ fieldname: "rent_amount", fieldtype: "Currency", label: __("Rent (leave as it is to keep the same)"), default: frm.doc.rent_amount },
		], (v) => call("renew", v).then((r) => r.message && frappe.set_route("Form", "Lease", r.message)), __("Renew as a new draft lease")), "Actions");
		button(frm.doc.dispute_open ? "Close the dispute" : "Mark as in dispute", () => frappe.prompt(
			{ fieldname: "note", fieldtype: "Small Text", label: frm.doc.dispute_open ? __("Why it is closed") : __("What the dispute is"), reqd: 1 },
			(v) => call("set_dispute", { open: frm.doc.dispute_open ? 0 : 1, note: v.note }), __("Dispute")), "Actions");
		if (frm.doc.dispute_open) frm.dashboard.add_comment(__("A dispute is open: the renters' ID images are kept until it is closed. {0}", [frappe.utils.escape_html(frm.doc.dispute_note || "")]), "orange", true);
	},
});
