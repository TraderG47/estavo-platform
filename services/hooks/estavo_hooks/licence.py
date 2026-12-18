"""A tenant's licence as estavo-hooks sees it: the newest genuine licence in ~/estavo-stack/licences/<tenant>/ (the copies
ops/license.py keeps; not secret). Used to refuse new sessions past the payment cut-off (spec 9.2)."""

import datetime as dt
import json

from estate_ops.licensing import core, keys


def current(cfg, tenant: dict, today: dt.date | None = None):
	"""core.State for the tenant. No genuine licence: payments are closed (the site shows its own grace)."""
	today = today or dt.date.today()
	best = None
	folder = cfg.licences_dir / tenant["id"]
	for f in sorted(folder.glob("*.json")) if folder.exists() else []:
		try:
			payload = core.verify(json.loads(f.read_text()), keys.PUBLIC_KEYS, site=tenant["site_name"])
		except (core.LicenceInvalid, ValueError, OSError):
			continue
		if best is None or str(payload.get("issued_at")) > str(best.get("issued_at")):
			best = payload
	if best is None:
		return core.evaluate(None, today=today, invalid_reason="no licence on the platform", invalid_since=today)
	return core.evaluate(best, today=today)
