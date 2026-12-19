#!/usr/bin/env python3
"""Cloudflare's IP ranges for estavo-hooks (spec 4.1, decision 4: hooks.flexsourceltd.com is proxied).

estavo-hooks believes CF-Connecting-IP only when NPM's peer (X-Real-IP) is inside these ranges. They live in
services/hooks/estavo_hooks/cloudflare_ranges.txt, shipped with the code.

    ops/cloudflare_ranges.py check     exit 1 (and show the difference) if Cloudflare's published list has changed
    ops/cloudflare_ranges.py refresh   rewrite the file from Cloudflare's list; then commit and redeploy estavo-hooks

Cloudflare's NPM access list must follow the same list (docs/npm-cloudflare-hooks.md)."""

import argparse
import datetime as dt
import pathlib
import sys
import urllib.request

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "services/hooks"))
from estavo_hooks.config import CLOUDFLARE_RANGES_FILE, parse_ranges  # noqa: E402

SOURCES = ("https://www.cloudflare.com/ips-v4", "https://www.cloudflare.com/ips-v6")
MIN_RANGES = 10  # a short answer is an error page, never a real list


def fetch(url: str) -> str:
	req = urllib.request.Request(url, headers={"User-Agent": "estavo-ops"})
	with urllib.request.urlopen(req, timeout=20) as r:
		return r.read().decode()


def published(get=fetch) -> tuple:
	nets = []
	for url in SOURCES:
		nets += parse_ranges(get(url))
	if len(nets) < MIN_RANGES:
		raise ValueError(f"only {len(nets)} ranges from Cloudflare: refusing to use that list")
	return tuple(nets)


def render(nets, today=None) -> str:
	today = today or dt.date.today().isoformat()
	head = [
		f"# Cloudflare's published ranges (www.cloudflare.com/ips-v4, /ips-v6), fetched {today}.",
		"# Only a request whose NPM peer (X-Real-IP) is inside these has its CF-Connecting-IP believed (spec 4.1, decision 4).",
		"# Refresh: ops/cloudflare_ranges.py refresh, then commit and redeploy estavo-hooks.",
	]
	return "\n".join(head + list(nets)) + "\n"


def diff(current, new) -> list:
	return [f"+ {n}" for n in new if n not in current] + [f"- {n}" for n in current if n not in new]


def main(argv=None, get=fetch, path=CLOUDFLARE_RANGES_FILE) -> int:
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument("command", choices=("check", "refresh"))
	args = ap.parse_args(argv)
	current = parse_ranges(pathlib.Path(path).read_text())
	new = published(get)
	changes = diff(current, new)
	for line in changes:
		print(line)
	if args.command == "check":
		print("Cloudflare's ranges unchanged" if not changes else "Cloudflare's ranges changed: run refresh, commit, redeploy hooks, update NPM's access list")
		return 1 if changes else 0
	if changes:
		pathlib.Path(path).write_text(render(new))
		print(f"written {path}: commit it, redeploy estavo-hooks and update NPM's access list")
	else:
		print("Cloudflare's ranges unchanged")
	return 0


if __name__ == "__main__":
	sys.exit(main())
