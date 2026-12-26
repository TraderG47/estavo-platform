#!/usr/bin/env python3
"""Generate docs/manual/client/02-settings.md (B2, Estate Settings) from the Estate Settings DocType and docs/manual/client/settings-guide.yaml.

    python3 tools/gen_settings_reference.py [--check] [--doctype PATH] [--templates PATH]

The DocType gives each field's label, default and who may change it (its permission level); the guide gives the words, in the reader's
language, and the grouping. Nothing is ever cut short. It refuses (exit 1): a field of the DocType that the guide does not place, a field in
the guide that the DocType does not have, and any text that uses an internal term (the list BANNED below). `--check` exits 1 when the committed
file is out of date. The WhatsApp template fields are listed in the appendix with the name and variables of each message, from the source."""
import ast
import json
import pathlib
import re
import sys

import yaml

REPO = pathlib.Path(__file__).resolve().parents[1]
DOCTYPE = REPO / "estate_ops/estate_ops/doctype/estate_settings/estate_settings.json"
TEMPLATES = REPO / "estate_ops/whatsapp/template_api.py"
GUIDE = REPO / "docs/manual/client/settings-guide.yaml"
OUT = REPO / "docs/manual/client/02-settings.md"
LAYOUT = ("Section Break", "Column Break", "Tab Break", "HTML", "Heading")
BANNED = ("site_config", "meta cloud", "doctype", "system manager", "phase 4", "level-2", "level 2", "permission level", "the master", "registry", "/p/<",
          "gateway event", "activity log", "estavo-hooks", "webhook", "json", "wabas")


def fields(path):
	d = json.loads(pathlib.Path(path).read_text())
	return {f["fieldname"]: f for f in d["fields"] if f["fieldtype"] not in LAYOUT}


def who(f) -> str:
	if f.get("read_only"):
		return "Filled in by the system"
	return {0: "Estate Administrator", 1: "Flexsource (not shown to you)", 2: "Flexsource (you can see it)"}.get(int(f.get("permlevel") or 0), "Flexsource")


def default_text(f, guide_default=None) -> str:
	if guide_default:
		return guide_default
	value = f.get("default")
	if f["fieldtype"] == "Check":
		return "On" if str(value) == "1" else "Off"
	if value in (None, ""):
		return "-"
	return str(value).replace("\n", "; ")


def _prompt_literals(path):
	"""NUMBER_CONFIRMATION_BODY and _FOOTER from whatsapp/prompts.py (plain string literals), read without importing Frappe."""
	out = {}
	for node in ast.parse(path.read_text()).body:
		if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in ("NUMBER_CONFIRMATION_BODY", "NUMBER_CONFIRMATION_FOOTER"):
			out[node.targets[0].id] = ast.literal_eval(node.value)
	return out


def templates(path):
	"""The WhatsApp messages from the source: [{key, name, field, body}], read without importing Frappe."""
	tree = ast.parse(pathlib.Path(path).read_text())
	keep = [n for n in tree.body if isinstance(n, ast.Assign) and any(getattr(t, "id", "") in ("PORTAL", "FOOTER", "PAY_BUTTON", "TEMPLATES") for t in n.targets)]
	ns = _prompt_literals(pathlib.Path(path).with_name("prompts.py"))  # the confirmation question's real text, so its variables are counted
	exec(compile(ast.Module(keep, []), str(path), "exec"), ns)  # nothing but literals and f-strings: no Frappe, no I/O
	return ns["TEMPLATES"]


def build(doctype=DOCTYPE, tpl_path=TEMPLATES):
	guide = yaml.safe_load(GUIDE.read_text())
	fs = fields(doctype)
	skip = set(guide.get("skip") or [])
	placed = {}
	for g in guide["groups"]:
		for name in g["fields"]:
			placed[name] = g
	wa = {n for n in fs if n.startswith("wa_template_") and n != "wa_template_set"}
	missing = sorted(n for n in fs if n not in placed and n not in skip and n not in wa)
	extra = sorted(n for n in placed if n not in fs)
	if missing or extra:
		sys.exit(f"settings-guide.yaml is out of step with the DocType: missing {missing}, unknown {extra}")
	text_blobs = []
	out = ["# B2 · Estate Settings", "",
	       "Applies to: main, 26 Dec 2026  ·  Status: DRAFT for review (batch 2, second pass)", "",
	       "Estate Settings is where your estate's rules are kept: open it from the desk, **Estate Settings**, and choose your estate. Everything here is "
	       "yours to change **unless the last column says Flexsource**. Where a value is shown to you but set by Flexsource, it is for your information.", "",
	       "**Automatic messages are switched on by Flexsource at go-live**, after your data (units, residents, contact numbers) has been checked together with "
	       "you. Until then no automatic message goes out on any channel. The switches for each kind of notice stay with your Estate Administrator. "
	       "The one exception is the visitor check-in notice, which follows its own switch (Access codes, below). A message you send yourself to one person is "
	       "not held either.", "",
	       "**Loosening your approval rules needs the Estate President:** raising a limit (Approvals, below) or switching off the approval of announcements "
	       "is held until the President approves it, while making the rules stricter (a lower limit, approval switched on) applies at once.", "",
	       "Every change is kept in the form's version history: who changed what, and when.", ""]
	for g in guide["groups"]:
		out += [f"## {g['title']}", ""]
		if g.get("intro"):
			out += [" ".join(g["intro"].split()), ""]
		out += ["| Setting | Default | Who may change | What it does |", "|---|---|---|---|"]
		for name, info in g["fields"].items():
			f = fs[name]
			effect = " ".join(info["effect"].split())
			text_blobs.append((name, effect + " " + (info.get("default") or "") + " " + (info.get("label") or f.get("label") or "")))
			out.append(f"| {info.get('label') or f.get('label') or name} | {default_text(f, info.get('default'))} | {who(f)} | {effect} |")
		out.append("")
	tpls = templates(tpl_path)
	out += ["## Appendix: the WhatsApp messages and their template names", "", " ".join(guide["template_appendix_note"].split()), "",
	        "| Message | Setting | Template name | Variables | Text |", "|---|---|---|---|---|"]
	seen = set()
	for t in tpls:
		field = t["field"]
		seen.add(field)
		label = fs[field].get("label") if field in fs else field
		body = re.sub(r"\s+", " ", t.get("body") or "").replace("|", "/")
		nvars = len(set(re.findall(r"\{\{(\d+)\}\}", body)))
		out.append(f"| {t['key'].replace('_', ' ')} | {label} | `{t['name']}` | {nvars} | {body} |")
	leftover = sorted(n for n in wa | {"owner_escalation_template"} if n not in seen and n in fs)
	for n in leftover:
		out.append(f"| (not in the starter set) | {fs[n].get('label') or n} | set by Flexsource | - | - |")
	out.append("")
	bad = [(n, w) for n, blob in text_blobs for w in BANNED if w in blob.lower()]
	if bad:
		sys.exit(f"internal terms in settings-guide.yaml: {bad}")
	return "\n".join(out)


def main():
	args = sys.argv[1:]
	doctype = pathlib.Path(args[args.index("--doctype") + 1]) if "--doctype" in args else DOCTYPE
	tpl = pathlib.Path(args[args.index("--templates") + 1]) if "--templates" in args else TEMPLATES
	text = build(doctype, tpl)
	if "--check" in args:
		if not OUT.exists() or OUT.read_text() != text:
			print("docs/manual/client/02-settings.md is out of date: run python3 tools/gen_settings_reference.py")
			sys.exit(1)
		return
	OUT.write_text(text)
	print(f"wrote {OUT.relative_to(REPO)}: {text.count(chr(10))} lines")


if __name__ == "__main__":
	main()
