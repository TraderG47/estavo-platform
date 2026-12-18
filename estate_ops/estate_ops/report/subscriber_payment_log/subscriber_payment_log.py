import frappe
from frappe import _
from frappe.utils import get_url, getdate

ALLOWED = {"Finance Office", "Estate Administrator", "Estate President", "System Manager", "Auditor"}


def execute(filters=None):
	"""Every payment attempt (and every payment) of a subscriber, with its transaction IDs: ours (KBE-...), Squad's,
	and the Payment Entry. Failed and expired attempts are listed too. Exportable from the report menu."""
	if not ALLOWED & set(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	filters = frappe._dict(filters or {})
	conditions, args = ["1 = 1"], {}
	if filters.get("customer"):
		conditions.append("gt.customer = %(customer)s")
		args["customer"] = filters.customer
	if filters.get("unit"):
		conditions.append("gt.unit = %(unit)s")
		args["unit"] = filters.unit
	if filters.get("status"):
		conditions.append("gt.status = %(status)s")
		args["status"] = filters.status
	if filters.get("from_date"):
		conditions.append("date(gt.creation) >= %(from_date)s")
		args["from_date"] = getdate(filters.from_date)
	if filters.get("to_date"):
		conditions.append("date(gt.creation) <= %(to_date)s")
		args["to_date"] = getdate(filters.to_date)
	rows = frappe.db.sql(
		f"""select gt.creation as date, gt.customer, gt.unit, gt.our_ref, gt.squad_transaction_ref, gt.net_amount, gt.base_fee as fee, gt.fee_vat as vat,
		gt.gross_amount, gt.status, gt.sender_name, gt.payment_entry, gt.payment_mode
		from `tabGateway Transaction` gt where {' and '.join(conditions)} order by gt.creation desc""",
		args, as_dict=True,
	)
	base = get_url()
	for r in rows:
		r["receipt"] = f"{base}/my-estate/receipt/{r.payment_entry}" if r.payment_entry else None
	return _columns(), rows


def _columns():
	return [
		{"label": _("Date"), "fieldname": "date", "fieldtype": "Datetime", "width": 150},
		{"label": _("Customer"), "fieldname": "customer", "fieldtype": "Link", "options": "Customer", "width": 160},
		{"label": _("Unit"), "fieldname": "unit", "fieldtype": "Link", "options": "Unit", "width": 130},
		{"label": _("Our reference"), "fieldname": "our_ref", "fieldtype": "Link", "options": "Gateway Transaction", "width": 230},
		{"label": _("Squad transaction reference"), "fieldname": "squad_transaction_ref", "fieldtype": "Data", "width": 220},
		{"label": _("Amount paid"), "fieldname": "net_amount", "fieldtype": "Currency", "width": 120},
		{"label": _("Fee"), "fieldname": "fee", "fieldtype": "Currency", "width": 100},
		{"label": _("VAT on fee"), "fieldname": "vat", "fieldtype": "Currency", "width": 100},
		{"label": _("Total transferred"), "fieldname": "gross_amount", "fieldtype": "Currency", "width": 130},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 110},
		{"label": _("Sender name"), "fieldname": "sender_name", "fieldtype": "Data", "width": 160},
		{"label": _("Payment Entry"), "fieldname": "payment_entry", "fieldtype": "Link", "options": "Payment Entry", "width": 150},
		{"label": _("Receipt"), "fieldname": "receipt", "fieldtype": "Data", "width": 260},
	]
