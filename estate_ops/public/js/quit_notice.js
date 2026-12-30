frappe.ui.form.on("Quit Notice", {
	refresh(frm) {
		const call = (method, args) => frappe.call({ method: `estate_ops.rentals.quits.${method}`, args: { name: frm.doc.name, ...args }, callback: (r) => {
			if (r.message && r.message.short) frappe.msgprint(__("This notice is shorter than the notice period allows (the earliest date was {0}). It is marked short.", [r.message.earliest]));
			frm.reload_doc();
		} });
		if (frm.doc.status === "Draft" && frm.doc.given_by === "Landlord") {
			if (frm.doc.short_notice) frm.dashboard.add_comment(__("The quit date is earlier than the notice period allows ({0}). You can still serve it; it will be marked short.", [frm.doc.earliest_date]), "orange", true);
			frm.add_custom_button(__("Serve the notice"), () => frappe.confirm(__("Serve the notice to the renter now? The notice period counts from today."), () => call("serve", {})));
		}
		if (["Served", "Acknowledged"].includes(frm.doc.status) && frm.doc.given_by === "Landlord") {
			frm.add_custom_button(__("Record service by hand or post"), () => frappe.prompt([
				{ fieldname: "how", label: __("How"), fieldtype: "Select", options: ["By hand", "By post"], reqd: 1 },
				{ fieldname: "served_on", label: __("Served on"), fieldtype: "Date", reqd: 1, default: frappe.datetime.get_today() },
				{ fieldname: "scan", label: __("Scan of the served copy"), fieldtype: "Attach", reqd: 1 },
			], (v) => call("record_service", v), __("Record service")));
		}
		if (frm.doc.status === "Served") {
			frm.add_custom_button(__("Record that the renter received it"), () => frappe.prompt({ fieldname: "note", label: __("Who, when, and how"), fieldtype: "Small Text", reqd: 1 }, (v) => call("record_acknowledgement", { note: v.note })));
		}
		if (frm.doc.status === "Holding over") {
			frm.add_custom_button(frm.doc.uo_enabled ? __("Stop charging use and occupation") : __("Charge use and occupation"), () => {
				if (frm.doc.uo_enabled) return call("set_use_and_occupation", { on: 0 });
				frappe.prompt([
					{ fieldname: "amount", fieldtype: "Currency", label: __("Per rent period (blank: the last rent)") },
					{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason (needed if the amount is not the last rent)") },
				], (v) => call("set_use_and_occupation", { on: 1, amount: v.amount, reason: v.reason }), __("Charge use and occupation"));
			});
		}
		if (["Draft", "Served", "Acknowledged", "Holding over"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Withdraw"), () => frappe.prompt({ fieldname: "reason", label: __("Why"), fieldtype: "Small Text", reqd: 1 }, (v) => call("withdraw", { reason: v.reason })));
		}
	},
});
