import frappe

ONBOARD_ROLES = {"Estate Office", "Estate Manager", "Estate President", "System Manager"}
OCCUPANT_ROLES = ("Primary Resident", "Household", "Staff")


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

	if role not in OCCUPANT_ROLES:
		frappe.throw(f"Role must be one of: {', '.join(OCCUPANT_ROLES)}")

	unit_doc = frappe.get_doc("Unit", unit_name)
	if unit_doc.unit_type == "Plot":
		frappe.throw("A plot cannot have residents.")
	if role == "Primary Resident":
		if any(r.is_primary and not r.active_to for r in unit_doc.occupants):
			frappe.throw("This unit already has a Primary Resident. Move them out or regroup them first.")
	else:
		# Household/Staff share the Primary Resident's Customer (their billing account).
		primary = next((r for r in unit_doc.occupants if r.is_primary and not r.active_to), None)
		if not primary:
			frappe.throw("Add the Primary Resident first: Household and Staff belong to the primary resident's household.")
		existing_customer = primary.customer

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

	unit = unit_doc
	unit.append(
		"occupants",
		{
			"contact": contact.name,
			"customer": customer,
			"role": role,
			"is_primary": 1 if role == "Primary Resident" else 0,
			"active_from": frappe.utils.today(),
		},
	)
	unit.save(ignore_permissions=True)

	frappe.db.commit()

	# Ask the new number to confirm it belongs to this person: the template, even with notifications
	# off (the number-confirmation prompt is exempt from the master switch).
	row = frappe.db.sql(
		"select name, parent as unit, contact, customer from `tabUnit Occupant` where parent = %s and contact = %s order by creation desc limit 1",
		(unit.name, contact.name), as_dict=True,
	)
	if row:
		try:
			from estate_ops.whatsapp.verification import prompt_unverified_occupancy

			prompt_unverified_occupancy(row[0])
			frappe.db.commit()
		except Exception:
			frappe.log_error(title="Onboard Resident: number-confirmation prompt not sent", message=f"{unit.name} {contact.name}")
	return {"customer": customer, "contact": contact.name}
