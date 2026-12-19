#!/usr/bin/env python3
"""Every module JSON record (doctype, report, page, workspace; not fixtures, which every migrate imports with force) changed since a base commit must carry a newer
`modified` than it had there: Frappe skips a file whose stamp is not newer than the site's copy, so a change without a
bumped stamp never reaches an existing site (1b's report roles and workspaces did not, 19 Dec).

  python tools/check_json_stamps.py [base]      (default: origin/main; exits 1 and lists the records otherwise)
"""

import json
import subprocess
import sys


def git(*args, check=True):
	return subprocess.run(["git", *args], capture_output=True, text=True, check=check).stdout


def records(data):
	return data if isinstance(data, list) else [data]


def stale(base: str) -> list:
	out = []
	for path in git("diff", "--name-only", f"{base}...HEAD", "--", "estate_ops/*.json").split():
		if "/fixtures/" in path:
			continue  # fixtures are imported with force on every migrate: their stamps do not matter
		try:
			new = json.loads(open(path).read())
			old = json.loads(git("show", f"{base}:{path}"))
		except (FileNotFoundError, subprocess.CalledProcessError, json.JSONDecodeError):
			continue  # added or removed: nothing on a site to be stale against
		before = {(r.get("doctype"), r.get("name")): r for r in records(old) if isinstance(r, dict)}
		for rec in records(new):
			if not isinstance(rec, dict) or not rec.get("modified"):
				continue  # no stamp: Frappe imports it on every migrate
			was = before.get((rec.get("doctype"), rec.get("name")))
			if was and was != rec and str(rec["modified"]) <= str(was.get("modified") or ""):
				out.append(f"{path}: {rec.get('doctype')} {rec.get('name')} changed, modified still {rec['modified']}")
	return out


if __name__ == "__main__":
	problems = stale(sys.argv[1] if len(sys.argv) > 1 else "origin/main")
	print("\n".join(problems) or "json stamps ok")
	sys.exit(1 if problems else 0)
