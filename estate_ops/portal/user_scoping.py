import frappe


def apply_company_user_permission(doc, method=None):
	"""Called on User after_insert/on_update. If estate_company is set
	(estate staff, not residents), make sure a matching 'Company' User
	Permission exists so that user only ever sees their own estate."""
	if not doc.get("estate_company"):
		return

	exists = frappe.db.exists(
		"User Permission",
		{
			"user": doc.name,
			"allow": "Company",
			"for_value": doc.estate_company,
		},
	)
	if exists:
		return

	frappe.get_doc(
		{
			"doctype": "User Permission",
			"user": doc.name,
			"allow": "Company",
			"for_value": doc.estate_company,
		}
	).insert(ignore_permissions=True)
