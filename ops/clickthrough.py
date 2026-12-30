"""Click through the main desk and portal pages of one site in headless Chromium and report JS errors (phase 1 check).

Runs inside a throwaway container from the ESTAVO image, which has chromium-headless-shell (Frappe's PDF engine) and
the `websockets` package; it drives the browser over the DevTools protocol. Never in the stack's own containers:

    ops/clickthrough.sh <site>

Desk is entered through the one-time Master link given as the third argument (minted by ops/clickthrough.sh). Screenshots
and report.json go to /out (mounted from ~/estavo-stack/clickthrough/<site>/)."""

import asyncio
import base64
import itertools
import json
import pathlib
import subprocess
import sys
import time

import requests
import websockets

SITE, TARGET = sys.argv[1], sys.argv[2]  # TARGET: ip:port of the frontend (sys.argv[3] is unused: it was a Master link, which checks never use)
CHECK_EMAIL = "estavo-check@estavo.example"
ORIGIN = sys.argv[4] if len(sys.argv) > 4 else f"http://{SITE}"  # where the browser goes: the admin name (https) once the admin channel is enforced
PUBLIC_ORIGIN = sys.argv[5] if len(sys.argv) > 5 else ORIGIN  # the public site name, where guests and residents go (the admin name only admits admin-only accounts)
PUBLIC_TARGET = sys.argv[6] if len(sys.argv) > 6 else TARGET
OUT = pathlib.Path("/out")
BASE = ORIGIN
HOST = BASE.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0]
PUBLIC_HOST = PUBLIC_ORIGIN.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0]
# Guest pages that must render for a person with no session (a 500 on any of these fails the deploy). Real links come from ops/tenant.py page-links in /out/links.json.
LINK_PAGES = ["pay link", "notice link", "rent registration link", "rent review link", "renewal offer link", "quit notice link", "exit certificate link"]
LINK_MARKERS = {"pay link": ("this link works for payments until",), "notice link": ("demo published announcement",), "rent registration link": ("send me a code",), "rent review link": ("view my notice",), "renewal offer link": ("view my notice",), "quit notice link": ("view my notice",), "exit certificate link": ("this certificate is genuine",)}
BAD_TEXT = ("internal server error", "traceback (most recent", "uncaught", "server error")
CHROME = "/usr/lib/chromium/chromium-headless-shell"
PORT = 9339

DESK = [
	"/app", "/desk", "/desk/estate-settings", "/desk/unit", "/desk/unit/new", "/desk/building", "/desk/access-code",
	"/desk/gate", "/desk/customer", "/desk/sales-invoice", "/desk/sales-invoice/new", "/desk/payment-entry",
	"/desk/estate-notice", "/desk/estate-notice/new", "/desk/user", "/desk/staff-access",
	"/desk/query-report/General Ledger", "/desk/gateway-transaction", "/desk/whatsapp-message-log",
	"/desk/move-out-request", "/desk/infraction", "/desk/setup-wizard",
]
# one record FORM of each service doctype (the 18 Dec fault refused every form of a switched-on service while lists still worked). The records come
# from estate_ops.demo_seed.seed_service_records; a doctype with no record is a failure on a seeded demo estate, not a pass.
FORMS = ["Gate", "Access Code", "Infraction", "Levy Run", "Access Hold", "Move Out Request", "Estate Notice"]
REFUSED = ("not permitted", "insufficient permission", "no permission", "not found")
GUEST = ["/login", "/my-estate", "/gate", "/does-not-exist-xyz"]
PORTAL = ["/my-estate", "/gate"]
IGNORE = ("favicon", "socket.io", "net::ERR_ABORTED")


class Tab:
	def __init__(self, ws):
		self.ws, self.ids, self.events, self.pending = ws, itertools.count(1), [], {}

	async def pump(self):
		async for raw in self.ws:
			msg = json.loads(raw)
			if "id" in msg and msg["id"] in self.pending:
				self.pending.pop(msg["id"]).set_result(msg)
			else:
				self.events.append(msg)

	async def call(self, method, **params):
		i = next(self.ids)
		fut = asyncio.get_running_loop().create_future()
		self.pending[i] = fut
		await self.ws.send(json.dumps({"id": i, "method": method, "params": params}))
		msg = await asyncio.wait_for(fut, 90)
		if "error" in msg:
			raise RuntimeError(f"{method}: {msg['error']}")
		return msg.get("result", {})


def errors_in(events):
	out = []
	for e in events:
		m, p = e.get("method"), e.get("params", {})
		if m == "Runtime.exceptionThrown":
			d = p.get("exceptionDetails", {})
			out.append("exception: " + (d.get("exception", {}).get("description") or d.get("text", ""))[:300])
		elif m == "Runtime.consoleAPICalled" and p.get("type") == "error":
			out.append("console: " + " ".join(str(a.get("value", a.get("description", ""))) for a in p.get("args", []))[:300])
		elif m == "Log.entryAdded" and p.get("entry", {}).get("level") == "error":
			en = p["entry"]
			out.append(f"log: {en.get('text', '')[:200]} {en.get('url', '')[:120]}")
	return [x for x in out if not any(i in x for i in IGNORE)]


async def run():
	ver = requests.get(f"http://127.0.0.1:{PORT}/json/version", timeout=10).json()
	tab_info = requests.put(f"http://127.0.0.1:{PORT}/json/new?about:blank", timeout=10).json()
	report = {"site": SITE, "browser": ver.get("Browser"), "pages": [], "forms": [], "public": []}
	async with websockets.connect(tab_info["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
		tab = Tab(ws)
		pump = asyncio.create_task(tab.pump())
		for domain in ("Page", "Runtime", "Log", "Network"):
			await tab.call(f"{domain}.enable")
		await tab.call("Emulation.setDeviceMetricsOverride", width=1366, height=900, deviceScaleFactor=1, mobile=False)

		async def visit(path, tag, base=None):
			tab.events.clear()
			await tab.call("Page.navigate", url=(base or BASE) + path)
			deadline = time.time() + 45
			while time.time() < deadline and not any(e.get("method") == "Page.loadEventFired" for e in tab.events):
				await asyncio.sleep(0.25)
			await asyncio.sleep(4)  # let desk's own requests and rendering finish
			status = next((e["params"]["response"]["status"] for e in tab.events
			               if e.get("method") == "Network.responseReceived" and e["params"].get("type") == "Document"), None)
			res = await tab.call("Runtime.evaluate", expression="JSON.stringify([location.pathname + location.search, document.title])",
			                     returnByValue=True)
			url, title = json.loads(res["result"]["value"])
			shot = await tab.call("Page.captureScreenshot", format="png")
			name = f"{tag}{path.split('?')[0].replace('/', '_')}.png".replace(" ", "-")
			(OUT / name).write_bytes(base64.b64decode(shot["data"]))
			report["pages"].append({"as": tag, "path": path, "status": status, "url": url, "title": title,
			                        "setup_wizard": "setup-wizard" in url and "setup-wizard" not in path,
			                        "errors": errors_in(tab.events)})

		async def public(label, path, expect, absent=()):
			"""A page a guest opens: it must answer `expect` (a status or tuple), show no server error, none of the `absent` text and raise no script error."""
			await visit(path, "public", PUBLIC_ORIGIN)
			page = report["pages"][-1]
			text = (await tab.call("Runtime.evaluate", returnByValue=True, expression="document.body ? document.body.innerText.slice(0, 6000).toLowerCase() : ''"))["result"].get("value", "")
			expect = expect if isinstance(expect, tuple) else (expect,)
			why = []
			if page["status"] not in expect:
				why.append(f"answered {page['status']}, expected {'/'.join(map(str, expect))}")
			if page["status"] is not None and page["status"] >= 500:
				why.append("a server error")
			why += ["page shows: " + w for w in BAD_TEXT if w in text]
			why += ["a wrong link shows real content: " + w for w in absent if w in text]
			why += page["errors"][:2]
			report["public"].append({"page": label, "path": path.split("/")[1] if path.startswith(("/p/", "/n/", "/rent-apply/")) else path, "ok": not why, "why": "; ".join(why), "_text": text})

		for path in GUEST:
			await visit(path, "guest", PUBLIC_ORIGIN)
		# A wrong or expired link answers a plain refusal page and must never show the real content. (Frappe answers 200 for these pages whatever the page code sets as its
		# status, so the status is not asserted beyond "not a server error"; docs/known-pitfalls.md.)
		for path, expect, absent in (("/login", 200, ()), ("/my-estate", (200, 302), ()), ("/gate", (200, 302), ()),
		                             ("/p/not-a-real-token", (200, 404, 410), LINK_MARKERS["pay link"]), ("/n/not-a-real-token", (200, 404, 410), LINK_MARKERS["notice link"]),
		                             ("/rent-apply/not-a-real-token", (200, 404, 410), LINK_MARKERS["rent registration link"]),
		                             ("/rent-review/not-a-real-token", (200, 404, 410), LINK_MARKERS["rent review link"]),
		                             ("/renewal-offer/not-a-real-token", (200, 404, 410), LINK_MARKERS["renewal offer link"]),
		                             ("/quit-notice/not-a-real-token", (200, 404, 410), LINK_MARKERS["quit notice link"]),
		                             ("/exit-check/not-a-real-code", (200, 404, 410), LINK_MARKERS["exit certificate link"])):
			await public("guest " + path.split("/")[1], path, expect, absent)
		try:
			links = json.loads((OUT / "links.json").read_text())
		except Exception:
			links = {"links": {}, "missing": ["no links file: ops/tenant.py page-links"]}
		for label in LINK_PAGES:
			path = links["links"].get(label)
			if not path:
				report["public"].append({"page": label, "path": "", "ok": False, "why": "no link to open: " + "; ".join(m for m in links["missing"] if m.startswith(label)) , "_text": ""})
				continue
			await public(label, path, 200)
			entry = report["public"][-1]
			if entry["ok"] and not any(m in entry["_text"] for m in LINK_MARKERS[label]):
				entry["ok"], entry["why"] = False, "page rendered but shows none of: " + ", ".join(LINK_MARKERS[label])
		for entry in report["public"]:
			entry.pop("_text", None)
		await visit("/login", "check-login")
		password = pathlib.Path("/run/check.pw").read_text().strip()  # the check account's password: mounted by clickthrough.sh, never printed or logged
		res = await tab.call("Runtime.evaluate", awaitPromise=True, returnByValue=True, expression=(
			"fetch('/api/method/login', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, "
			"body: new URLSearchParams({usr: %s, pwd: %s})}).then(r => r.status)" % (json.dumps(CHECK_EMAIL), json.dumps(password))))
		if res["result"].get("value") != 200:
			raise SystemExit(f"the check account could not sign in (HTTP {res['result'].get('value')}): ops/tenant.py check-account <tenant>")
		del password
		for path in DESK:
			await visit(path, "admin")
		for path in PORTAL:
			await visit(path, "admin-portal")
		for doctype in FORMS:
			res = await tab.call("Runtime.evaluate", awaitPromise=True, returnByValue=True, expression=(
				"fetch('/api/resource/' + encodeURIComponent(%s) + '?limit_page_length=1&fields=%%5B%%22name%%22%%5D', {credentials: 'same-origin'})"
				".then(r => r.status === 200 ? r.json() : {status: r.status}).then(j => JSON.stringify(j))" % json.dumps(doctype)))
			listed = json.loads(res["result"].get("value") or "{}")
			rows = listed.get("data") or []
			if not rows:
				report["forms"].append({"doctype": doctype, "ok": False, "why": f"no record to open (list answered {listed.get('status', 'empty')})"})
				continue
			path = "/desk/%s/%s" % (doctype.lower().replace(" ", "-"), rows[0]["name"])
			await visit(path, "form")
			page = report["pages"][-1]
			text = (await tab.call("Runtime.evaluate", returnByValue=True, expression="document.body.innerText.slice(0, 4000).toLowerCase()"))["result"].get("value", "")
			refused = [w for w in REFUSED if w in text]
			report["forms"].append({"doctype": doctype, "name": rows[0]["name"], "ok": not refused and not page["errors"],
				"why": ("page says: " + refused[0]) if refused else ("; ".join(page["errors"][:2]) if page["errors"] else "")})
		pump.cancel()
	return report


def main():
	OUT.mkdir(exist_ok=True)
	chrome = subprocess.Popen([CHROME, f"--remote-debugging-port={PORT}", "--remote-allow-origins=*", "--no-sandbox",
	                           f"--host-resolver-rules=MAP {HOST} {TARGET}, MAP {PUBLIC_HOST} {PUBLIC_TARGET}", "--ignore-certificate-errors", "--disable-gpu", "about:blank"],
	                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	try:
		for _ in range(60):
			try:
				requests.get(f"http://127.0.0.1:{PORT}/json/version", timeout=2)
				break
			except requests.RequestException:
				time.sleep(0.5)
		report = asyncio.run(run())
	finally:
		chrome.terminate()
	(OUT / "report.json").write_text(json.dumps(report, indent=1))
	print(report["browser"])
	for p in report["pages"]:
		flag = "WIZARD " if p["setup_wizard"] else ""
		print(f"{p['as']:13} {p['status']} {p['path']:36} -> {p['url'][:46]:46} {flag}{len(p['errors'])} errors")
		for e in p["errors"][:5]:
			print("      " + e)
	bad_public = [x for x in report["public"] if not x["ok"]]
	print("public pages: %d rendered, %d failed" % (len(report["public"]) - len(bad_public), len(bad_public)))
	for x in report["public"]:
		print("  %-26s %-28s %s %s" % (x["page"], x["path"], "ok  " if x["ok"] else "FAIL", x.get("why", "")))
	bad = [f for f in report["forms"] if not f["ok"]] + bad_public
	print("record forms: %d opened, %d refused or empty" % (len(report["forms"]) - len(bad), len(bad)))
	for f in report["forms"]:
		print("  %-18s %s %s" % (f["doctype"], "ok  " if f["ok"] else "FAIL", f.get("why", "")))
	if bad:
		sys.exit(1)


if __name__ == "__main__":
	main()
