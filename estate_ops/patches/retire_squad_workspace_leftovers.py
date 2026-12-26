"""Remove what the Squad-era desk left behind (26 Dec): the number card "Squad Clearing balance" (its method no longer exists, so any workspace that
showed it failed to open) and the workspace "Estate Accountant" that held it (the old name of the Finance Office workspace, which has had its own
cards since the roles were renamed). Every custom number card whose method does not resolve is removed the same way, with its place in any workspace.
The fixtures never held these: they were records created on the sites by an earlier build."""

import frappe

OLD_WORKSPACES = ("Estate Accountant",)


def resolves(method: str) -> bool:
	try:
		frappe.get_attr(method)
		return True
	except Exception:
		return False


def execute():
	for card in frappe.get_all("Number Card", filters={"is_standard": 0}, fields=["name", "method"]):
		if card.method and not resolves(card.method):
			for row in frappe.get_all("Workspace Number Card", filters={"number_card_name": card.name}, fields=["name", "parent"]):
				frappe.db.delete("Workspace Number Card", row.name)
			frappe.delete_doc("Number Card", card.name, ignore_permissions=True, force=True)
	for name in OLD_WORKSPACES:
		if frappe.db.exists("Workspace", name):
			frappe.delete_doc("Workspace", name, ignore_permissions=True, force=True)
