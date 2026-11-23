"""Access code history: one data builder shared by the WhatsApp
`CODES REPORT <period>` PDF and the Desk "Access Code History" report, so the
two always agree.

Final status of a code (what a person reading the history wants):
Used, Expired (time ran out), Cancelled (with reason), or Still active.
"""

import frappe
from frappe.utils import add_to_date, format_datetime, get_datetime, now_datetime
from frappe.utils.pdf import get_pdf

from estate_ops.access import gates
from estate_ops.access.service import format_minutes

PERIOD_HINT = "Reports cover up to 4 weeks. Use CODES REPORT 1w, 2w, 3w or 4w (default 1w)."
FINAL_STATUSES = ("Still active", "Used", "Expired", "Cancelled")
DISPLAY_DT = "d MMM, h:mm a"  # "5 Nov, 2:52 PM"; the year is in the report header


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
		return "Expired", "Expired (time)"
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
		fields=["parent", "used_on", "gate", "guard", "headcount", "note", "issuer_notice_status", "issuer_notice_reason"],
		order_by="used_on asc",
	):
		uses_by_parent.setdefault(use.parent, []).append(
			{
				"used_on": use.used_on,
				"gate": use.gate or "",
				"guard": _user_name(use.guard),
				"guard_label": gates.guard_label(use.guard),
				"headcount": use.headcount,
				"note": use.note or "",
				"notice_status": use.issuer_notice_status or "",
				"notice_reason": use.issuer_notice_reason or "",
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
				"cancel_reason": c.cancel_reason or "",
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


def checkin_lines(row: dict) -> list[str]:
	"""One line per check-in: time · gate · people · guard."""
	return [f"{fmt(u['used_on'])} · {u['gate'] or '-'} · {u['headcount']} · {u.get('guard_label') or u.get('guard') or '-'}" for u in row["checkins"]]


def notice_lines(row: dict) -> list[str]:
	"""One line per check-in, in the same order as checkin_lines: the issuer-notice status
	(Sent / Delivered / Read / Failed / Skipped, with the reason for a skip)."""
	out = []
	for u in row["checkins"]:
		status = u.get("notice_status") or "-"
		if status == "Skipped" and u.get("notice_reason"):
			status = f"Skipped ({u['notice_reason']})"
		out.append(status)
	return out


def uses_text(row: dict) -> str:
	"""used/allowed, e.g. 3/4 (Standard codes: 0/1 or 1/1)."""
	return f"{row['uses_count']}/{row['max_uses']}"


_REPORT_HTML = """
<style>
	body, table, td, th, div, span { font-family: sans-serif; font-size: 7.5pt; }
	body { color: #111; margin: 0; }
	div.h1 { font-size: 10pt; font-weight: bold; margin: 0 0 1px; }
	.h2, .h3 { margin: 0 0 1px; color: #333; }
	.summary { margin: 5px 0 6px; padding: 3px 6px; background: #f1f3f5; border: 1px solid #d0d5da; }
	.summary b { margin-right: 10px; }
	table.codes { border-collapse: collapse; width: 100%; table-layout: fixed; }
	table.codes th, table.codes td { border: 1px solid #b8bec4; padding: 2px 3px; text-align: left; vertical-align: top; overflow: hidden; }
	table.codes th { background: #e3e7ea; }
	thead { display: table-header-group; }
	tr { page-break-inside: avoid; }
	td.num { text-align: right; }
	td.dt { white-space: nowrap; }
	.chk div { white-space: nowrap; }
	span.chip { display: inline-block; padding: 0 4px; border-radius: 3px; font-weight: bold; font-size: 7pt; color: #fff; }
	.chip-Used { background: #15803d; }
	.chip-Still { background: #1d4ed8; }
	.chip-Expired { background: #6b7280; }
	.chip-Cancelled { background: #b91c1c; }
	div.reason { font-size: 6.5pt; color: #7f1d1d; }
	.muted { color: #666; }
</style>
<div class="h1">Access code history &mdash; {{ estate }} &middot; {{ unit }}</div>
<div class="h2">Requested by <b>{{ requester }}</b> ({{ scope }}) &middot; Period&nbsp;<b>{{ period_from }}</b> to <b>{{ period_to }}</b> ({{ weeks }} week(s))</div>
<div class="h3">Generated <b>{{ generated }}</b> ({{ tz }} time)</div>
<div class="summary">
	<b>{{ summary.total }} codes</b>
	Standard {{ summary.by_type.Standard }} &nbsp;&middot;&nbsp; Special {{ summary.by_type.Special }} &nbsp;&middot;&nbsp;
	Used {{ summary.by_status["Used"] }} &nbsp;&middot;&nbsp; Expired {{ summary.by_status["Expired"] }} &nbsp;&middot;&nbsp;
	Cancelled {{ summary.by_status["Cancelled"] }} &nbsp;&middot;&nbsp; Still active {{ summary.by_status["Still active"] }}
</div>
{% if rows %}
<table class="codes">
	<colgroup>
		<col style="width:2.5%"><col style="width:5%"><col style="width:11%"><col style="width:5.5%"><col style="width:10%">
		<col style="width:9%"><col style="width:5.5%"><col style="width:9%"><col style="width:5%"><col style="width:21%"><col style="width:16.5%">
	</colgroup>
	<thead>
		<tr><th>#</th><th>Code</th><th>Visitor</th><th>Type</th><th>Created by</th><th>Created</th><th>Validity</th>
			<th>Valid until</th><th>Uses</th><th>Check-ins (time &middot; gate &middot; people &middot; guard)</th><th>Final status</th></tr>
	</thead>
	<tbody>
	{% for r in rows %}
		<tr>
			<td class="num">{{ loop.index }}</td>
			<td>{{ r.masked_code }}</td>
			<td>{{ r.visitor }}</td>
			<td>{{ r.code_type }}</td>
			<td>{{ r.created_by }}</td>
			<td class="dt">{{ fmt(r.created_at) }}</td>
			<td>{{ r.validity }}</td>
			<td class="dt">{{ fmt(r.valid_until) }}</td>
			<td>{{ uses_text(r) }}</td>
			<td class="chk">{% for line in checkin_lines(r) %}<div>{{ line }}</div>{% else %}<span class="muted">&mdash;</span>{% endfor %}</td>
			<td><span class="chip chip-{{ r.final_status.split(' ')[0] }}">{{ chip_text[r.final_status] }}</span>
				{% if r.final_status == "Cancelled" and r.cancel_reason %}<div class="reason">{{ r.cancel_reason }}</div>{% endif %}</td>
		</tr>
	{% endfor %}
	</tbody>
</table>
{% else %}
<p class="muted">No access codes were created in this period.</p>
{% endif %}
"""

CHIP_TEXT = {"Used": "Used", "Still active": "Still active", "Expired": "Expired (time)", "Cancelled": "Cancelled"}

PDF_OPTIONS = {
	"page-size": "A4",
	"orientation": "Landscape",
	"margin-top": "8mm",
	"margin-bottom": "12mm",
	"margin-left": "8mm",
	"margin-right": "8mm",
	"footer-center": "Page [page] of [topage]",
	"footer-font-size": "7",
	"footer-spacing": "3",
}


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
			"checkin_lines": checkin_lines,
			"uses_text": uses_text,
			"chip_text": CHIP_TEXT,
		},
	)


def build_pdf(**kwargs) -> bytes:
	return get_pdf(render_html(**kwargs), options=dict(PDF_OPTIONS))


def weeks_window(weeks: int):
	end = now_datetime()
	return add_to_date(end, weeks=-weeks), end
