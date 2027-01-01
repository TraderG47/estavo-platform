#!/usr/bin/env python3
"""Build the operations manual (docs/manual) as three PDFs (Gabriel, 26 Dec):

  ESTAVO-Platform-Manual.pdf   chapters A0 to A12, cover "ESTAVO Platform Manual - Flexsource internal"
  ESTAVO-Client-Manual.pdf     chapters B0 to B13, cover "ESTAVO Client Manual"
  ESTAVO-Resident-Guide.pdf    B11 alone, short and printable
  ESTAVO-Quick-Start-Cards.pdf one printable card per role (docs/manual/quickstart), each on exactly one page; no cover, no contents

    python3 tools/build_manual_pdf.py [--out ~/estavo-stack/manual]

Nothing is installed on the host: the script runs itself inside a throwaway container of the stack's own image (`estavo-platform:main`, which already
carries markdown-it and WeasyPrint), with no network, the repository read-only and only the output folder writable. Each PDF has a cover, a table of
contents, page numbers, a footer "Built from main @ <commit>, <date>" on every page, the status markers kept visible (Live, Built, Coming), tables that
wrap instead of running off the page (a chapter with a very wide table is set in landscape), and code in monospace.

The client and resident PDFs hold no platform chapter, and the build FAILS if either contains an internal term (the same list B2 is checked against,
`BANNED` in tools/gen_settings_reference.py). An image a chapter refers to that does not exist is not faked: a "screenshot to come" box is printed in its
place and the missing files are listed at the end (and in the build's exit message)."""
import argparse
import datetime as dt
import html
import importlib.util
import pathlib
import re
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
MANUAL = REPO / "docs/manual"
IMAGE = "estavo-platform:main"
DEFAULT_OUT = pathlib.Path.home() / "estavo-stack/manual"
WIDE_COLUMNS = 7  # a table with this many columns or more puts its chapter in landscape

BOOKS = {
	"ESTAVO-Platform-Manual.pdf": {"title": "ESTAVO Platform Manual", "subtitle": "Flexsource internal", "dir": "platform", "label": "A", "check_terms": False},
	"ESTAVO-Client-Manual.pdf": {"title": "ESTAVO Client Manual", "subtitle": "", "dir": "client", "label": "B", "check_terms": True},
	"ESTAVO-Resident-Guide.pdf": {"title": "ESTAVO Resident Guide", "subtitle": "", "dir": "client", "label": "B", "check_terms": True, "only": "11-resident-guide.md"},
	"ESTAVO-Quick-Start-Cards.pdf": {"title": "ESTAVO Quick-Start Cards", "subtitle": "", "dir": "quickstart", "label": "Q", "check_terms": True, "cards": True},
}

CSS = """
@page { size: A4; margin: 20mm 16mm 22mm 16mm;
  @bottom-left { content: "%(footer)s"; font-size: 7.5pt; color: #666; }
  @bottom-right { content: "Page " counter(page); font-size: 7.5pt; color: #666; } }
@page land { size: A4 landscape; margin: 16mm 12mm 20mm 12mm;
  @bottom-left { content: "%(footer)s"; font-size: 7.5pt; color: #666; }
  @bottom-right { content: "Page " counter(page); font-size: 7.5pt; color: #666; } }
@page cover { margin: 0; @bottom-left { content: none; } @bottom-right { content: none; } }
body { font-family: "DejaVu Sans", sans-serif; font-size: 9.5pt; line-height: 1.4; color: #1f2937; }
section.cover { page: cover; height: 297mm; padding: 70mm 22mm 0 22mm; box-sizing: border-box; background: #f3f4f6; page-break-after: always; }
section.cover h1 { font-size: 30pt; margin: 0 0 6mm 0; border: none; }
section.cover p { font-size: 13pt; color: #4b5563; }
section.cover .built { margin-top: 90mm; font-size: 9pt; }
nav.toc { page-break-after: always; }
nav.toc h2 { font-size: 16pt; }
nav.toc ul { list-style: none; padding-left: 0; margin: 0; }
nav.toc li { margin: 1.2mm 0; }
nav.toc li.ch { font-weight: bold; margin-top: 3mm; }
nav.toc li.sub { margin-left: 6mm; font-size: 8.5pt; }
nav.toc a { color: #111827; text-decoration: none; }
nav.toc a::after { content: leader('.') target-counter(attr(href url), page); }
section.chapter { page-break-before: always; }
section.landscape { page: land; }
h1 { font-size: 18pt; border-bottom: 1.5pt solid #374151; padding-bottom: 2mm; margin-top: 0; }
h2 { font-size: 13pt; margin-top: 7mm; color: #111827; }
h3 { font-size: 11pt; margin-top: 5mm; }
p.status { font-size: 8.5pt; padding: 1mm 2.5mm; border-left: 3pt solid #9ca3af; background: #f9fafb; margin: 1mm 0 3mm 0; }
p.status.live { border-left-color: #16a34a; } p.status.built { border-left-color: #d97706; } p.status.coming { border-left-color: #6b7280; background: #f3f4f6; }
table { width: 100%; border-collapse: collapse; table-layout: fixed; font-size: 8pt; margin: 2mm 0 4mm 0; }
th, td { border: 0.5pt solid #9ca3af; padding: 1.2mm 1.6mm; vertical-align: top; word-wrap: break-word; overflow-wrap: anywhere; }
th { background: #e5e7eb; text-align: left; }
tr { page-break-inside: avoid; }
pre { font-family: "DejaVu Sans Mono", monospace; font-size: 7.4pt; background: #f4f4f5; border: 0.5pt solid #d4d4d8; padding: 2mm; white-space: pre-wrap; overflow-wrap: anywhere; page-break-inside: auto; }
code { font-family: "DejaVu Sans Mono", monospace; font-size: 0.88em; background: #f4f4f5; overflow-wrap: anywhere; }
pre code { background: none; font-size: inherit; }
div.shot { border: 1pt dashed #9ca3af; background: #f9fafb; color: #6b7280; padding: 8mm 4mm; text-align: center; margin: 3mm 0; font-size: 9pt; }
img { max-width: 100%; height: auto; display: block; margin: 2mm 0; }
blockquote { border-left: 2pt solid #d1d5db; margin-left: 0; padding-left: 4mm; color: #4b5563; }
"""


# -- the pure parts (tested without the renderer) ---------------------------------------------------------------------------------
def chapters(book: dict) -> list:
	"""[(path, id, title)] of a book, in order. Only the one file for the resident guide."""
	files = sorted((MANUAL / book["dir"]).glob("[0-9][0-9]-*.md"))
	if book.get("only"):
		files = [f for f in files if f.name == book["only"]]
	out = []
	for f in files:
		first = f.read_text().split("\n", 1)[0]
		if book.get("cards"):
			out.append((f, f.stem.split("-", 1)[0], re.sub(r"^#\s+", "", first).strip()))
			continue
		m = re.match(r"#\s+([AB]\d+)\s+·\s+(.*)", first)
		out.append((f, m.group(1) if m else f.stem, m.group(2).strip() if m else f.stem))
	return out


def banned_terms():
	spec = importlib.util.spec_from_file_location("gen_settings_reference", REPO / "tools/gen_settings_reference.py")
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod.BANNED


def internal_terms_in(text: str, banned) -> list:
	"""The internal terms a client-facing text uses (case-insensitive), the same check B2 is held to."""
	low = text.lower()
	return sorted({w for w in banned if w in low})


def status_class(markdown_line: str) -> str:
	low = markdown_line.lower()
	if "coming" in low:
		return "coming"
	if "built" in low:
		return "built"
	return "live" if "live" in low else ""


def footer_text(commit: str, branch: str, date: str) -> str:
	return f"Built from {branch} @ {commit}, {date}"


def widest_table(markdown: str) -> int:
	"""The most columns in any table of a chapter (a header row followed by a |---| rule)."""
	widest, lines = 0, markdown.split("\n")
	for i, line in enumerate(lines[:-1]):
		if line.lstrip().startswith("|") and re.match(r"^\s*\|?\s*:?-{3,}", lines[i + 1].lstrip().lstrip("|")):
			widest = max(widest, len([c for c in line.strip().strip("|").split("|")]))
	return widest


def missing_screenshots(markdown: str, chapter_dir: pathlib.Path) -> list:
	return [m.group(1) for m in re.finditer(r"!\[[^\]]*\]\(([^)\s]+)\)", markdown) if not (chapter_dir / m.group(1)).exists()]


def shot_box(src: str) -> str:
	return f'<div class="shot">Screenshot to come<br><small>{html.escape(src)}</small></div>'


# -- rendering (inside the container) -------------------------------------------------------------------------------------------------------
def render_chapter(path: pathlib.Path, cid: str, number: int, md) -> tuple:
	"""(html of the chapter, [h2 headings (id, text)], [missing images])."""
	text = path.read_text()
	body = md.render(text)
	missing = []

	def image(m):
		src = m.group(1)
		if (path.parent / src).exists():
			return m.group(0)
		missing.append(src)
		return shot_box(src)

	body = re.sub(r'<img src="([^"]+)"[^>]*>', image, body)
	heads = []

	def heading(m):
		level, inner = m.group(1), m.group(2)
		hid = f"c{number}-h{len(heads)}"
		if level == "2":
			heads.append((hid, re.sub(r"<[^>]+>", "", inner)))
		return f'<h{level} id="{hid}">{inner}</h{level}>' if level in ("2", "3") else m.group(0)

	body = re.sub(r"<h([23])>(.*?)</h\1>", heading, body, flags=re.S)
	body = re.sub(r"<h1>(.*?)</h1>", lambda m: f'<h1 id="c{number}">{m.group(1)}</h1>', body, count=1, flags=re.S)
	body = re.sub(r"<p><em>(Status:.*?)</em></p>", lambda m: f'<p class="status {status_class(m.group(1))}">{m.group(1)}</p>', body, flags=re.S)
	wide = widest_table(text) >= WIDE_COLUMNS
	return f'<section class="chapter{" landscape" if wide else ""}">{body}</section>', heads, missing


def overflowing(rendered) -> list:
	"""[(page number, box tag)] for any box whose right edge is beyond its page's: the check that tables wrap instead of running off the page."""
	found = []
	for number, page in enumerate(rendered.pages, 1):
		box = page._page_box
		limit = box.position_x + box.margin_width() + 1
		for child in box.descendants():
			right = getattr(child, "position_x", 0) + (child.margin_width() if hasattr(child, "margin_width") else 0)
			if right > limit and getattr(child, "element_tag", None) not in (None, "html", "body"):
				found.append((number, child.element_tag))
	return found


def build_book(name: str, book: dict, out_dir: pathlib.Path, commit: str, branch: str, date: str) -> list:
	from markdown_it import MarkdownIt
	from weasyprint import HTML

	md = MarkdownIt("commonmark", {"html": False}).enable("table")
	chs = chapters(book)
	if not chs:
		raise SystemExit(f"{name}: no chapters found")
	if book["check_terms"]:
		banned, trips = banned_terms(), []
		for path, cid, _ in chs:
			trips += [f"{cid}: {w!r}" for w in internal_terms_in(path.read_text(), banned)]
		if trips:
			raise SystemExit(f"{name}: BUILD FAILED, internal terms in a client-facing book:\n  " + "\n  ".join(trips))
	if book.get("cards"):
		return build_cards(name, book, chs, md, out_dir, commit, branch, date)
	parts, toc, missing = [], [], []
	for n, (path, cid, title) in enumerate(chs):
		chapter_html, heads, miss = render_chapter(path, cid, n, md)
		parts.append(chapter_html)
		missing += [(cid, m) for m in miss]
		toc.append(f'<li class="ch"><a href="#c{n}">{html.escape(cid)} · {html.escape(title)}</a></li>' + "".join(f'<li class="sub"><a href="#{hid}">{html.escape(t)}</a></li>' for hid, t in heads))
	subtitle = f"<p>{html.escape(book['subtitle'])}</p>" if book["subtitle"] else ""
	cover = (f'<section class="cover"><h1>{html.escape(book["title"])}{" — " + html.escape(book["subtitle"]) if book["subtitle"] else ""}</h1>'
	         f'<p class="built">{html.escape(footer_text(commit, branch, date))}</p></section>')
	doc = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{html.escape(book["title"])}</title><style>{CSS.replace("%(footer)s", footer_text(commit, branch, date).replace(chr(34), ""))}</style></head>'
	       f'<body>{cover}<nav class="toc"><h2>Contents</h2><ul>{"".join(toc)}</ul></nav>{"".join(parts)}</body></html>')
	out_dir.mkdir(parents=True, exist_ok=True)
	rendered = HTML(string=doc, base_url=str(MANUAL / book["dir"])).render()
	rendered.write_pdf(str(out_dir / name))
	over = overflowing(rendered)
	print(f"{name}: {len(rendered.pages)} pages" + (f"; {len(over)} box(es) run past the page edge on pages {sorted({p for p, _ in over})}" if over else "; nothing runs off the page"))
	if over:
		raise SystemExit(f"{name}: BUILD FAILED, content runs off the page: {over[:5]}")
	return missing


CARD_CSS = """
section.card { page-break-before: always; font-size: 10pt; line-height: 1.35; }
section.card:first-of-type { page-break-before: auto; }
section.card h1 { font-size: 17pt; }
section.card h2 { font-size: 11.5pt; margin-top: 4mm; margin-bottom: 1.5mm; }
section.card ol, section.card ul { margin: 1mm 0; padding-left: 6mm; }
section.card li { margin: 0.8mm 0; }
"""


def build_cards(name: str, book: dict, chs: list, md, out_dir: pathlib.Path, commit: str, branch: str, date: str) -> list:
	"""One printable card per file, each on exactly one page (a card that runs to a second page fails the build: shorten it)."""
	from weasyprint import HTML

	parts, missing = [], []
	for n, (path, cid, title) in enumerate(chs):
		body, _heads, miss = render_chapter(path, cid, n, md)
		parts.append(body.replace('<section class="chapter">', '<section class="card">', 1))
		missing += [(cid, m) for m in miss]
	css = (CSS + CARD_CSS).replace("%(footer)s", footer_text(commit, branch, date).replace(chr(34), ""))
	doc = f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{html.escape(book["title"])}</title><style>{css}</style></head><body>{"".join(parts)}</body></html>'
	out_dir.mkdir(parents=True, exist_ok=True)
	rendered = HTML(string=doc, base_url=str(MANUAL / book["dir"])).render()
	rendered.write_pdf(str(out_dir / name))
	print(f"{name}: {len(rendered.pages)} pages for {len(chs)} cards")
	over = overflowing(rendered)
	if over:
		raise SystemExit(f"{name}: BUILD FAILED, content runs off the page: {over[:5]}")
	if len(rendered.pages) != len(chs):
		raise SystemExit(f"{name}: BUILD FAILED, {len(chs)} cards made {len(rendered.pages)} pages: every card must fit on one page")
	return missing


def in_container(args) -> int:
	out, failed, all_missing = pathlib.Path(args.out), [], {}
	for name, book in BOOKS.items():
		try:
			missing = build_book(name, book, out, args.commit, args.branch, args.date)
		except SystemExit as e:
			failed.append(str(e))
			continue
		all_missing[name] = missing
		print(f"built {out / name}")
	seen = sorted({(c, m) for ms in all_missing.values() for c, m in ms})
	if seen:
		print("Screenshots the chapters refer to that do not exist yet (a 'screenshot to come' box is printed in their place):")
		for cid, m in seen:
			print(f"  {cid}: {m}")
	if failed:
		print("\n".join(failed), file=sys.stderr)
		return 1
	return 0


def git(*args) -> str:
	return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True).stdout.strip()


def main():
	ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
	ap.add_argument("--out", default=str(DEFAULT_OUT), help="where the PDFs go (default ~/estavo-stack/manual, not in git)")
	ap.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
	ap.add_argument("--commit", default="")
	ap.add_argument("--branch", default="")
	ap.add_argument("--date", default="")
	args = ap.parse_args()
	if args.inside:
		return in_container(args)
	commit, current = git("rev-parse", "--short", "HEAD"), git("rev-parse", "--abbrev-ref", "HEAD")
	main_commit = git("rev-parse", "--short", "main")
	branch = "main" if commit == main_commit else current
	out = pathlib.Path(args.out).expanduser()
	out.mkdir(parents=True, exist_ok=True)
	cmd = ["docker", "run", "--rm", "--network", "none", "--user", "1000", "-v", f"{REPO}:/repo:ro", "-v", f"{out}:/out", "-w", "/repo",
	       "--entrypoint", "/home/frappe/frappe-bench/env/bin/python", IMAGE, "tools/build_manual_pdf.py", "--inside", "--out", "/out",
	       "--commit", commit, "--branch", branch, "--date", args.date or dt.date.today().isoformat()]
	rc = subprocess.run(cmd).returncode
	if rc == 0:
		print(f"PDFs are in {out}/")
	return rc


if __name__ == "__main__":
	sys.exit(main())
