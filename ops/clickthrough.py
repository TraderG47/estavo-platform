"""Click through the main desk and portal pages of one site in headless Chromium and report JS errors (phase 1 check).

Runs inside a throwaway container from the ESTAVO image, which has chromium-headless-shell (Frappe's PDF engine) and
the `websockets` package; it drives the browser over the DevTools protocol. Never in the stack's own containers:

    ops/clickthrough.sh <site>

The Administrator password is read from the file mounted at /run/secrets/admin and never printed. Screenshots and
report.json go to /out (mounted from ~/estavo-stack/clickthrough/<site>/)."""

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

SITE, TARGET = sys.argv[1], sys.argv[2]  # TARGET: ip:port of the frontend
OUT = pathlib.Path("/out")
BASE = f"http://{SITE}"
CHROME = "/usr/lib/chromium/chromium-headless-shell"
PORT = 9339

DESK = [
	"/app", "/desk", "/desk/estate-settings", "/desk/unit", "/desk/unit/new", "/desk/building", "/desk/access-code",
	"/desk/gate", "/desk/customer", "/desk/sales-invoice", "/desk/sales-invoice/new", "/desk/payment-entry",
	"/desk/estate-notice", "/desk/estate-notice/new", "/desk/user", "/desk/staff-access",
	"/desk/query-report/General Ledger", "/desk/gateway-transaction", "/desk/whatsapp-message-log",
	"/desk/move-out-request", "/desk/infraction", "/desk/setup-wizard",
]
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


async def run(sid):
	ver = requests.get(f"http://127.0.0.1:{PORT}/json/version", timeout=10).json()
	tab_info = requests.put(f"http://127.0.0.1:{PORT}/json/new?about:blank", timeout=10).json()
	report = {"site": SITE, "browser": ver.get("Browser"), "pages": []}
	async with websockets.connect(tab_info["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
		tab = Tab(ws)
		pump = asyncio.create_task(tab.pump())
		for domain in ("Page", "Runtime", "Log", "Network"):
			await tab.call(f"{domain}.enable")
		await tab.call("Emulation.setDeviceMetricsOverride", width=1366, height=900, deviceScaleFactor=1, mobile=False)

		async def visit(path, tag):
			tab.events.clear()
			await tab.call("Page.navigate", url=BASE + path)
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
			name = f"{tag}{path.replace('/', '_')}.png".replace(" ", "-")
			(OUT / name).write_bytes(base64.b64decode(shot["data"]))
			report["pages"].append({"as": tag, "path": path, "status": status, "url": url, "title": title,
			                        "setup_wizard": "setup-wizard" in url and "setup-wizard" not in path,
			                        "errors": errors_in(tab.events)})

		for path in GUEST:
			await visit(path, "guest")
		await tab.call("Network.setCookie", name="sid", value=sid, domain=SITE, path="/", httpOnly=True)
		for path in DESK:
			await visit(path, "admin")
		for path in PORTAL:
			await visit(path, "admin-portal")
		pump.cancel()
	return report


def main():
	OUT.mkdir(exist_ok=True)
	pwd = pathlib.Path("/run/secrets/admin").read_text().strip()
	s = requests.Session()
	r = s.post(f"http://{TARGET}/api/method/login", data={"usr": "Administrator", "pwd": pwd}, headers={"Host": SITE}, timeout=60)
	del pwd
	if r.status_code != 200 or "sid" not in s.cookies:
		sys.exit(f"login failed: HTTP {r.status_code}")
	chrome = subprocess.Popen([CHROME, f"--remote-debugging-port={PORT}", "--remote-allow-origins=*", "--no-sandbox",
	                           f"--host-resolver-rules=MAP {SITE} {TARGET}", "--disable-gpu", "about:blank"],
	                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	try:
		for _ in range(60):
			try:
				requests.get(f"http://127.0.0.1:{PORT}/json/version", timeout=2)
				break
			except requests.RequestException:
				time.sleep(0.5)
		report = asyncio.run(run(s.cookies["sid"]))
	finally:
		chrome.terminate()
		s.post(f"http://{TARGET}/api/method/logout", headers={"Host": SITE, "X-Frappe-CSRF-Token": "x"}, timeout=30)
	(OUT / "report.json").write_text(json.dumps(report, indent=1))
	print(report["browser"])
	for p in report["pages"]:
		flag = "WIZARD " if p["setup_wizard"] else ""
		print(f"{p['as']:13} {p['status']} {p['path']:36} -> {p['url'][:46]:46} {flag}{len(p['errors'])} errors")
		for e in p["errors"][:5]:
			print("      " + e)


if __name__ == "__main__":
	main()
