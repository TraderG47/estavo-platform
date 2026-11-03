import frappe

ONBOARD_ROLES = {"Estate Office", "Estate Manager", "System Manager"}


@frappe.whitelist()
def onboard_resident(
	unit_name: str,
	first_name: str,
	last_name: str,
	mobile_no: str,
	role: str,
	existing_customer: str = None,
):
	"""Creates (or reuses) a Customer + Contact and attaches them to a Unit
	as an occupant — the single-resident counterpart to the bulk CSV import
	(see docs/bulk-onboarding.md). Reused for one resident at a time by the
	Estate Office role."""
	if not ONBOARD_ROLES & set(frappe.get_roles()):
		frappe.throw("Not permitted", frappe.PermissionError)

	if existing_customer:
		customer = existing_customer
	else:
		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": f"{first_name} {last_name}".strip(),
				"customer_type": "Individual",
			}
		).insert(ignore_permissions=True).name

	contact = frappe.get_doc(
		{
			"doctype": "Contact",
			"first_name": first_name,
			"last_name": last_name,
			# mobile_no itself is read-only — Contact derives it from
			# whichever phone_nos row has is_primary_mobile_no=1.
			"phone_nos": [
				{"phone": mobile_no, "is_primary_phone": 1, "is_primary_mobile_no": 1}
			],
		}
	)
	contact.append("links", {"link_doctype": "Customer", "link_name": customer})
	contact.insert(ignore_permissions=True)

	unit = frappe.get_doc("Unit", unit_name)
	unit.append(
		"occupants",
		{
			"contact": contact.name,
			"customer": customer,
			"role": role,
			"is_primary": role in ("Owner", "Tenant"),
			"active_from": frappe.utils.today(),
		},
	)
	unit.save(ignore_permissions=True)

	frappe.db.commit()
	return {"customer": customer, "contact": contact.name}
