"""Idempotent test fixtures for hand-testing Phase 3 on a live site.

    bench --site <site> execute estate_ops.access.test_data.create_phase3_test_data

Creates (or reuses) on unit TEST-01:
  * the existing primary occupant ("TEST Resident") is made a code requester
    (can_generate_codes=1) - NOT given special-code rights, so the refusal path
    can be tested;
  * a second occupant "Test Occupant Two" (Household, verified, code requester,
    **special-code right granted**) with a clearly fake number;
  * a guard user (Security Gate role only) who logs in at /login and lands on
    /gate. The password is generated on first creation and returned ONCE.
"""

import frappe
from frappe.utils import now_datetime, today

UNIT = "TEST-01"
SECOND_PHONE = "08000000002"
GUARD_EMAIL = "test.guard@residents.invalid"


def create_phase3_test_data():
	out = {}
	unit = frappe.get_doc("Unit", UNIT)
	primary = next(r for r in unit.occupants if r.is_primary)
	primary.can_generate_codes = 1
	out["primary_contact"] = primary.contact

	second = next((r for r in unit.occupants if frappe.db.get_value("Contact", r.contact, "first_name") == "Test Occupant Two"), None)
	if not second:
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Test Occupant Two",
				"phone_nos": [{"phone": SECOND_PHONE, "is_primary_phone": 1, "is_primary_mobile_no": 1}],
			}
		)
		contact.append("links", {"link_doctype": "Customer", "link_name": primary.customer})
		contact.insert(ignore_permissions=True)
		unit.append(
			"occupants",
			{
				"contact": contact.name,
				"customer": primary.customer,
				"role": "Household",
				"is_primary": 0,
				"can_generate_codes": 1,
				"can_generate_special_codes": 1,
				"active_from": today(),
				"authorised_by": primary.contact,
				"authorised_on": now_datetime(),
				"whatsapp_verified": 1,
			},
		)
	unit.save(ignore_permissions=True)  # grants special rights as Administrator == manager
	unit.reload()
	second = next(r for r in unit.occupants if frappe.db.get_value("Contact", r.contact, "first_name") == "Test Occupant Two")
	if second.active_to or not second.can_generate_codes or not second.can_generate_special_codes:
		# Re-running after a REMOVE test restores the second occupant.
		second.active_to = None
		second.can_generate_codes = 1
		second.can_generate_special_codes = 1
		unit.save(ignore_permissions=True)
	out["second_contact"] = second.contact
	out["second_mobile"] = frappe.db.get_value("Contact", second.contact, "mobile_no")

	if not frappe.db.exists("User", GUARD_EMAIL):
		password = frappe.generate_hash(length=12)
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": GUARD_EMAIL,
				"first_name": "Test Guard",
				"send_welcome_email": 0,
				"user_type": "Website User",
				"is_placeholder_email": 1,
				"new_password": password,
				"roles": [{"role": "Security Gate"}],
			}
		)
		user.insert(ignore_permissions=True)
		out["guard_password"] = password  # shown once, only on creation
	out["guard_email"] = GUARD_EMAIL
	frappe.db.commit()
	return out
