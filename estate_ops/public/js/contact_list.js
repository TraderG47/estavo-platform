// Bulk tagging (announcements): select contacts, then Actions > Add tag / Remove tag.
(function () {
	const settings = frappe.listview_settings["Contact"] || (frappe.listview_settings["Contact"] = {});
	const previous = settings.onload;
	settings.onload = function (listview) {
		if (previous) previous(listview);
		if (!["Estate Office", "Estate Manager", "Estate President", "System Manager"].some((r) => frappe.user.has_role(r))) return;
		[[__("Add tag"), 0], [__("Remove tag"), 1]].forEach(([label, remove]) => {
			listview.page.add_actions_menu_item(label, () => {
				const contacts = listview.get_checked_items(true);
				if (!contacts.length) return frappe.msgprint(__("Select some contacts first."));
				frappe.prompt({ fieldname: "tag", fieldtype: "Link", options: "Contact Tag", label: __("Tag"), reqd: 1 }, (values) => {
					frappe.call({ method: "estate_ops.announcements.tags.bulk_tag", args: { contacts, tag: values.tag, remove } })
						.then((r) => { frappe.show_alert({ message: __("{0} contacts changed", [r.message]), indicator: "green" }); listview.refresh(); });
				}, label);
			});
		});
	};
})();
