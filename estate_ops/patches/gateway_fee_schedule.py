"""The processing fee the payer adds on top moves from Estate Settings onto each gateway account (Squad and Paystack charge
differently). Every Squad account that has no schedule of its own gets the values its estate has today, so Squad's results do not
change: 1%, cap 1,000, VAT as set (off on production). A PENDING session keeps the amounts it was issued with (its snapshot).
Estate Settings keeps the payer-facing rules (minimum payment, pay-ahead cap, transfer window, reconciliation). Safe to re-run:
an account that already has its own schedule is left alone."""

import frappe

DT = "Estate Payment Gateway"


def execute():
	if not frappe.db.has_column(DT, "own_fee_schedule"):
		return
	for name in frappe.get_all(DT, filters={"provider": "Squad", "own_fee_schedule": 0}, pluck="name"):
		company = frappe.db.get_value("Estate Settings", {"active_gateway_account": name}, "company") or frappe.db.get_value(
			"Estate Payment Gateway Company", {"parent": name}, "company"
		)
		values = {"fee_percent": 1, "fee_cap": 1000, "fee_vat_enabled": 1, "fee_vat_percent": 7.5}  # the Estate Settings defaults
		if company and frappe.db.exists("Estate Settings", company):
			row = frappe.db.get_value(
				"Estate Settings", company, ["gateway_surcharge_percent", "gateway_surcharge_cap", "surcharge_vat_enabled", "surcharge_vat_percent"], as_dict=True
			)
			for field, source in (("fee_percent", "gateway_surcharge_percent"), ("fee_cap", "gateway_surcharge_cap"), ("fee_vat_enabled", "surcharge_vat_enabled"), ("fee_vat_percent", "surcharge_vat_percent")):
				if row.get(source) is not None:
					values[field] = row[source]
		values.update(fee_flat=0, fee_flat_waived_below=0, own_fee_schedule=1)
		frappe.db.set_value(DT, name, values, update_modified=False)
	frappe.db.commit()
