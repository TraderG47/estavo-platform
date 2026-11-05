"""Access code history: one data builder shared by the WhatsApp
`CODES REPORT <period>` PDF and the Desk "Access Code History" report, so the
two always agree.

Final status of a code (what a person reading the history wants):
Used, Expired (time ran out), Cancelled (with reason), or Still active.
"""

import frappe
from frappe.utils import add_to_date, format_datetime, get_datetime, now_datetime
from frappe.utils.pdf import get_pdf

from estate_ops.access.service import format_minutes

PERIOD_HINT = "Reports cover up to 4 weeks. Use CODES REPORT 1w, 2w, 3w or 4w (default 1w)."
FINAL_STATUSES = ("Still active", "Used", "Expired", "Cancelled")
DISPLAY_DT = "d MMM yyyy, h:mm a"


def parse_period_weeks(text: str):
	"""'', '1w'..'4w' -> weeks (default 1); anything else -> None."""
	text = (text or "").strip().lower()
	if not text:
		return 1
	if text.endswith("w") and text[:-1].isdigit() and 1 <= int(text[:-1]) <= 4:
		return int(text[:-1])
	return None


def mask_code(code: str) -> str:
	"""79••53: first two and last two digits only."""
	code = code or ""
	if len(code) <= 4:
		return "•" * len(code)
	return code[:2] + "••" + code[-2:]


def final_status(status: str, valid_to, reason: str | None, now) -> tuple[str, str]:
	"""(final status, human label)."""
	if status == "Used":
		return "Used", "Used"
	if status == "Cancelled":
		return "Cancelled", f"Cancelled ({reason})" if reason else "Cancelled"
	if status == "Expired" or get_datetime(valid_to) < now:
		return "Expired", "Expired (time ran out)"
	return "Still active", "Still active"


def _user_name(user):
	return (user and frappe.db.get_value("User", user, "full_name")) or user or ""


def collect(
	unit: str | None = None,
	requested_by: str | None = None,
	from_datetime=None,
	to_datetime=None,
	code_type: str | None = None,
	final: str | None = None,
	respect_permissions: bool = False,
) -> list[dict]:
	"""History rows, newest first. `from/to_datetime` bound the creation time."""
	filters = []
	if unit:
		filters.append(["unit", "=", unit])
	if requested_by:
		filters.append(["requested_by", "=", requested_by])
	if code_type:
		filters.append(["code_type", "=", code_type])
	if from_datetime:
		filters.append(["creation", ">=", from_datetime])
	if to_datetime:
		filters.append(["creation", "<=", to_datetime])

	getter = frappe.get_list if respect_permissions else frappe.get_all
	codes = getter(
		"Access Code",
		filters=filters,
		fields=[
			"name", "code", "visitor", "code_type", "unit", "company", "requested_by", "issued_by",
			"creation", "valid_from", "valid_to", "max_uses", "uses_count", "status", "cancel_reason",
		],
		order_by="creation desc",
		limit_page_length=0,
	)
	if not codes:
		return []

	uses_by_parent: dict[str, list] = {}
	for use in frappe.get_all(
		"Access Code Use",
		filters={"parent": ["in", [c.name for c in codes]], "parenttype": "Access Code"},
		fields=["parent", "used_on", "gate", "guard", "headcount", "note"],
		order_by="used_on asc",
	):
		uses_by_parent.setdefault(use.parent, []).append(
			{
				"used_on": use.used_on,
				"gate": use.gate or "",
				"guard": _user_name(use.guard),
				"headcount": use.headcount,
				"note": use.note or "",
			}
		)

	now = now_datetime()
	rows = []
	for c in codes:
		status, status_label = final_status(c.status, c.valid_to, c.cancel_reason, now)
		if final and status != final:
			continue
		if c.requested_by:
			created_by = frappe.db.get_value("Contact", c.requested_by, "full_name") or c.requested_by
		else:
			created_by = f"{_user_name(c.issued_by)} (staff)" if c.issued_by else "Estate office"
		minutes = round((get_datetime(c.valid_to) - get_datetime(c.valid_from)).total_seconds() / 60)
		rows.append(
			{
				"name": c.name,
				"code": c.code,
				"masked_code": mask_code(c.code),
				"visitor": c.visitor,
				"code_type": c.code_type,
				"unit": c.unit,
				"company": c.company,
				"created_by": created_by,
				"created_at": c.creation,
				"validity": format_minutes(minutes),
				"valid_until": c.valid_to,
				"max_uses": c.max_uses,
				"uses_count": c.uses_count,
				"final_status": status,
				"status_label": status_label,
				"checkins": uses_by_parent.get(c.name, []),
			}
		)
	return rows


def summarise(rows: list[dict]) -> dict:
	by_type = {"Standard": 0, "Special": 0}
	by_status = {s: 0 for s in FINAL_STATUSES}
	for r in rows:
		by_type[r["code_type"]] = by_type.get(r["code_type"], 0) + 1
		by_status[r["final_status"]] += 1
	return {"total": len(rows), "by_type": by_type, "by_status": by_status}


def fmt(dt) -> str:
	return format_datetime(dt, DISPLAY_DT) if dt else ""


_REPORT_HTML = """
<style>
	body { font-family: sans-serif; font-size: 11px; color: #111; }
	h1 { font-size: 18px; margin: 0 0 4px; }
	.meta td { padding: 1px 12px 1px 0; vertical-align: top; }
	.meta td:first-child { color: #555; }
	table.grid { border-collapse: collapse; width: 100%; margin-top: 8px; }
	table.grid th, table.grid td { border: 1px solid #bbb; padding: 3px 5px; text-align: left; vertical-align: top; }
	table.grid th { background: #eee; }
	.summary td { padding: 2px 14px 2px 0; }
	.code { margin-top: 10px; page-break-inside: avoid; }
	.code h3 { font-size: 12px; margin: 0 0 3px; background: #f3f3f3; padding: 3px 5px; }
	.status-Used { color: #0a6; } .status-Cancelled { color: #b00; }
	.status-Expired { color: #777; } .status-Still { color: #06c; }
	.muted { color: #666; }
</style>
<h1>Access code history</h1>
<table class="meta">
	<tr><td>Estate</td><td><b>{{ estate }}</b></td></tr>
	<tr><td>Unit</td><td><b>{{ unit }}</b></td></tr>
	<tr><td>Requested by</td><td><b>{{ requester }}</b> ({{ scope }})</td></tr>
	<tr><td>Period covered</td><td><b>{{ period_from }}</b> to <b>{{ period_to }}</b> ({{ weeks }} week(s))</td></tr>
	<tr><td>Generated</td><td><b>{{ generated }}</b> ({{ tz }} time)</td></tr>
</table>

<h3>Summary</h3>
<table class="summary">
	<tr><td><b>{{ summary.total }}</b> code(s)</td>
		<td>Standard: <b>{{ summary.by_type.Standard }}</b></td>
		<td>Special: <b>{{ summary.by_type.Special }}</b></td></tr>
	<tr><td>By final status:</td>
		<td>Used: <b>{{ summary.by_status["Used"] }}</b></td>
		<td>Expired: <b>{{ summary.by_status["Expired"] }}</b></td>
		<td>Cancelled: <b>{{ summary.by_status["Cancelled"] }}</b></td>
		<td>Still active: <b>{{ summary.by_status["Still active"] }}</b></td></tr>
</table>

{% for r in rows %}
<div class="code">
	<h3>{{ r.masked_code }} &mdash; {{ r.visitor }}
		<span class="status-{{ r.final_status.split(' ')[0] }}">[{{ r.status_label }}]</span></h3>
	<table class="grid">
		<tr><th>Type</th><th>Created by</th><th>Created at</th><th>Validity chosen</th><th>Valid until</th>
			{% if r.code_type == "Special" %}<th>Max uses</th><th>Used</th>{% endif %}</tr>
		<tr><td>{{ r.code_type }}</td><td>{{ r.created_by }}</td><td>{{ fmt(r.created_at) }}</td>
			<td>{{ r.validity }}</td><td>{{ fmt(r.valid_until) }}</td>
			{% if r.code_type == "Special" %}<td>{{ r.max_uses }}</td><td>{{ r.uses_count }}</td>{% endif %}</tr>
	</table>
	{% if r.checkins %}
	<table class="grid">
		<tr><th>Check-in</th><th>Gate</th><th>Guard</th>{% if r.code_type == "Special" %}<th>Headcount</th>{% endif %}</tr>
		{% for u in r.checkins %}
		<tr><td>{{ fmt(u.used_on) }}</td><td>{{ u.gate }}</td><td>{{ u.guard }}</td>
			{% if r.code_type == "Special" %}<td>{{ u.headcount }}</td>{% endif %}</tr>
		{% endfor %}
	</table>
	{% else %}
	<div class="muted">No check-ins recorded.</div>
	{% endif %}
</div>
{% else %}
<p class="muted">No access codes were created in this period.</p>
{% endfor %}
"""


def render_html(*, estate, unit, requester, scope, weeks, period_from, period_to, rows) -> str:
	return frappe.render_template(
		_REPORT_HTML,
		{
			"estate": estate,
			"unit": unit,
			"requester": requester,
			"scope": scope,
			"weeks": weeks,
			"period_from": format_datetime(period_from, "d MMM yyyy"),
			"period_to": format_datetime(period_to, "d MMM yyyy"),
			"generated": format_datetime(now_datetime(), "d MMM yyyy, h:mm a"),
			"tz": frappe.utils.get_system_timezone().split("/")[-1],
			"summary": summarise(rows),
			"rows": rows,
			"fmt": fmt,
		},
	)


def build_pdf(**kwargs) -> bytes:
	return get_pdf(render_html(**kwargs))


def weeks_window(weeks: int):
	end = now_datetime()
	return add_to_date(end, weeks=-weeks), end
