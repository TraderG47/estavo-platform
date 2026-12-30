"""ops/check_stack.sh `_http`: a request with no answer never shows the previous body, is retried once, and says so (30 Dec: a connection failure read "Invalid login credentials")."""
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = (Path(__file__).resolve().parents[2] / "ops" / "check_stack.sh").read_text()
LOGFUNC = re.search(r"^_log_no_answer\(\) \{.*?^\}\n", SCRIPT, re.S | re.M).group(0)
FUNC = re.search(r"^_http\(\) \{.*?^\}\n", SCRIPT, re.S | re.M).group(0)


LAST = {}


def run(calls):
	"""`calls`: what a fake curl does on each call: an HTTP code, or 'drop' (no answer, exit 7). Returns (stdout, stderr, body after, curl calls)."""
	with tempfile.TemporaryDirectory() as d:
		d = Path(d)
		(d / "bin").mkdir()
		stub = d / "bin" / "curl"
		stub.write_text(textwrap.dedent(f"""\
			#!/usr/bin/env bash
			n=$(cat {d}/n 2>/dev/null || echo 0); n=$((n+1)); echo $n > {d}/n
			plan=({' '.join(calls)}); what=${{plan[$((n-1))]}}
			out=; while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done
			if [ "$what" = drop ]; then echo 000; exit 7; fi
			echo "body-of-call-$n" > "$out"; echo "$what"
			"""))
		stub.chmod(0o755)
		(d / "w").mkdir()
		(d / "w" / "body").write_text("STALE: Invalid login credentials")
		script = f'W={d}/w\nRETRY_LOG={d}/retries.log\n{LOGFUNC}\n{FUNC}\nsleep() {{ :; }}\ncode=$(_http curl -s http://x/y)\necho "code=$code"\ncat "$W/body"\n'
		r = subprocess.run(["bash", "-c", script], env={**os.environ, "PATH": f"{d}/bin:{os.environ['PATH']}"}, capture_output=True, text=True)
		LAST["log"] = (d / "retries.log").read_text() if (d / "retries.log").exists() else ""
		return r.stdout, r.stderr, (d / "n").read_text().strip()


class TestHttp(unittest.TestCase):
	def test_a_normal_answer_is_returned_with_its_own_body_and_not_retried(self):
		out, err, calls = run(["200"])
		self.assertIn("code=200", out)
		self.assertIn("body-of-call-1", out)
		self.assertEqual((calls, err), ("1", ""))

	def test_an_http_error_is_never_retried(self):
		out, _err, calls = run(["401", "200"])
		self.assertIn("code=401", out)
		self.assertEqual(calls, "1")

	def test_no_answer_is_retried_once_out_loud(self):
		out, err, calls = run(["drop", "200"])
		self.assertIn("code=200", out)
		self.assertIn("body-of-call-2", out)
		self.assertEqual(calls, "2")
		self.assertIn("no response (curl exit 7)", err)
		self.assertRegex(LAST["log"], r"== \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ no answer \(curl exit 7\) from http://x/y")  # kept, with its time

	def test_a_normal_answer_leaves_no_retry_log(self):
		run(["200"])
		self.assertEqual(LAST["log"], "")

	def test_no_answer_twice_is_000_with_an_empty_body_never_the_previous_one(self):
		out, err, calls = run(["drop", "drop"])
		self.assertIn("code=000", out)
		self.assertNotIn("STALE", out)
		self.assertNotIn("Invalid login", out)
		self.assertEqual(calls, "2")
		self.assertIn("curl exit 7", err)


if __name__ == "__main__":
	unittest.main()
