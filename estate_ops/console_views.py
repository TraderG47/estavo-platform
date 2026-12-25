"""The Master console's read-only screens (console v1, spec 4.2). Everything here runs on the console site only, for the operator role
only, and only reads: the figures come from estavo-hooks through the console's own credential (`ops/console.py hooks-credential`),
and nothing is posted, changed or sent from these screens. The one way into a client's own site is the Open link (single sign-on)."""
import re

import frappe

from estate_ops.payments import hooks_client
from estate_ops.sso import OPERATOR_ROLE

CLIENT_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
PERIOD = re.compile(r"^\d{4}-\d{2}$")
NUMBER = re.compile(r"^[A-Z]{2,4}-\d{4}-\d{1,8}$")


def require_operator():
	"""Console site and operator role, or a refusal. Guests are sent to sign in by the pages themselves."""
	if not frappe.conf.get("estavo_console"):
		frappe.throw("Not found", frappe.DoesNotExistError)
	if OPERATOR_ROLE not in frappe.get_roles():
		frappe.throw("Operators only", frappe.PermissionError)


def read(path: str) -> dict:
	"""GET one of estavo-hooks' console views. A failure is returned as {"error": ...} so that a screen still draws."""
	try:
		return hooks_client.call("GET", "/v1/console" + path)
	except hooks_client.HooksError as e:
		return {"error": str(e)}


def money(value) -> str:
	if value is None:
		return "-"
	return f"₦{float(value):,.2f}"


def clients() -> dict:
	return read("/clients")


def client(client_id: str) -> dict:
	if not CLIENT_ID.match(client_id or ""):
		return {"error": "no such client"}
	return read(f"/c/{client_id}")


def platform() -> dict:
	return read("/platform")


@frappe.whitelist(methods=["GET"])
def document(client_id: str, kind: str, a: str, b: str = ""):
	"""Download one document of a client as a PDF: kind `statement` or `invoice` of a month (a = 2027-01), `renewal` (a = number),
	or `receipt` (a = number). Operators only; it asks estavo-hooks for the stored document and renders nothing itself."""
	require_operator()
	if not CLIENT_ID.match(client_id or ""):
		frappe.throw("No such client.")
	if kind in ("statement", "invoice") and PERIOD.match(a or ""):
		path, name = f"/c/{client_id}/statements/{a}/{kind}", f"{kind}-{client_id}-{a}.pdf"
	elif kind == "renewal" and NUMBER.match(a or ""):
		path, name = f"/c/{client_id}/invoices/{a}", f"{a}.pdf"
	elif kind == "receipt" and NUMBER.match(a or ""):
		path, name = f"/c/{client_id}/receipts/{a}", f"{a}.pdf"
	else:
		frappe.throw("No such document.")
	try:
		content = hooks_client.call_bytes("/v1/console" + path)
	except hooks_client.HooksError:
		frappe.throw("That document is not available.")
	frappe.local.response.update({"filename": name, "filecontent": content, "type": "pdf"})
