#!/usr/bin/env python3
"""Turn a failed `bench run-tests` log into GitHub annotations that can be read without signing in.

    tools/ci_test_report.py /tmp/tests.log

Prints ::error lines: the summary, the distinct causes (exception line, how many tests, the first such test) and the
first failures with only their last stack frames (Frappe's tracebacks list every local variable, which would fill an
annotation before reaching the exception)."""
import collections
import re
import sys

ANSI = re.compile(r"\x1b\[[0-9;]*m")
HEADER = re.compile(r"^ *(FAIL|ERROR)[: ] +(\S+) \(([^)]*)\)")
EXC = re.compile(r"^[A-Za-z_][\w.]*(: .*)?$")  # an unindented "module.Name: message" line after the last frame
FRAME = re.compile(r'^  File "([^"]+)", line (\d+), in (\S+)')


def annotate(title: str, text: str, limit: int = 6000) -> None:
	text = text[:limit].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
	print(f"::error title={title}::{text}")


def blocks(lines):
	"""[(header, [lines])] for each failure block."""
	out, cur = [], None
	for line in lines:
		if HEADER.match(line):
			cur = (line.strip(), [])
			out.append(cur)
		elif cur is not None and not line.startswith("====="):
			cur[1].append(line)
	return out


def digest(body):
	"""The last frames (file:line in function, and its code line) and the exception line of one failure."""
	frames, exc, last = [], "", -1
	for i, line in enumerate(body):
		m = FRAME.match(line)
		if m:
			code = body[i + 1].strip() if i + 1 < len(body) else ""
			frames.append(f"{m.group(1).split('/apps/')[-1]}:{m.group(2)} in {m.group(3)}: {code}")
			last = i
	for line in body[last + 1:]:
		if EXC.match(line) and line not in ("Stderr:", "Traceback (most recent call last):"):
			exc = line.strip()
			break
	return frames[-4:], exc[:400]


def main(path: str) -> None:
	lines = [ANSI.sub("", l.rstrip("\n")) for l in open(path, errors="replace")]
	summary = [l for l in lines if l.startswith(("Ran ", "FAILED", "OK"))]
	found = blocks(lines)
	if not found:
		annotate("tests failed", "\n".join(summary + lines[-40:]))
		return
	causes = collections.OrderedDict()
	for header, body in found:
		frames, exc = digest(body)
		key = re.sub(r"\b[0-9a-f]{6,}\b|\d+", "#", exc) or "(no exception line)"
		causes.setdefault(key, [exc, 0, header, frames])[1] += 1
	modules = collections.Counter(HEADER.match(h).group(3).rsplit(".", 2)[0] for h, _ in found)
	annotate("tests failed", "\n".join(summary + [f"{n:4}  {m}" for m, n in modules.most_common(25)]))
	text = []
	for exc, n, header, frames in sorted(causes.values(), key=lambda c: -c[1])[:8]:
		text += [f"[{n} tests] {exc}", f"  first: {header}", *("    " + f for f in frames), ""]
	annotate("failure causes", "\n".join(text), 12000)


if __name__ == "__main__":
	main(sys.argv[1])
