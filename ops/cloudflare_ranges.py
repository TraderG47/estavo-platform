#!/usr/bin/env python3
"""Cloudflare's IP ranges: the reference for the webcontrol VPS firewall (spec 4.1, decision 4).

That firewall admits only Cloudflare's ranges to NPM, which is why estavo-hooks trusts CF-Connecting-IP on every request
from NPM. The list it should match is ops/cloudflare_ranges.txt. Check it at least once a year (and on any Cloudflare
notice), and bring the VPS firewall in line when it changes.

    ops/cloudflare_ranges.py check     exit 1 (and show the difference) if Cloudflare's published list has changed
    ops/cloudflare_ranges.py refresh   rewrite the file from Cloudflare's list; commit it, then update the VPS firewall"""

import argparse
import datetime as dt
import ipaddress
import pathlib
import sys
import urllib.request

REPO = pathlib.Path(__file__).resolve().parent.parent
CLOUDFLARE_RANGES_FILE = REPO / "ops/cloudflare_ranges.txt"

SOURCES = ("https://www.cloudflare.com/ips-v4", "https://www.cloudflare.com/ips-v6")
MIN_RANGES = 10  # a short answer is an error page, never a real list


def parse_ranges(text: str) -> tuple:
	"""The networks of a ranges file: one per line, # comments and blank lines ignored. Raises ValueError on a bad line."""
	nets = []
	for line in text.splitlines():
		line = line.split("#", 1)[0].strip()
		if line:
			nets.append(str(ipaddress.ip_network(line, strict=True)))
	return tuple(nets)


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
		"# The webcontrol VPS firewall must admit only these to NPM (spec 4.1, decision 4). Check yearly.",
		"# Refresh: ops/cloudflare_ranges.py refresh, commit, then update the VPS firewall.",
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
		print("Cloudflare's ranges unchanged" if not changes else "Cloudflare's ranges changed: run refresh, commit, then update the webcontrol VPS firewall")
		return 1 if changes else 0
	if changes:
		pathlib.Path(path).write_text(render(new))
		print(f"written {path}: commit it, then update the webcontrol VPS firewall")
	else:
		print("Cloudflare's ranges unchanged")
	return 0


if __name__ == "__main__":
	sys.exit(main())
