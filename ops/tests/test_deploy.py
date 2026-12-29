"""ops/deploy.sh: the steps run in order, and a failing step stops the deploy (no step is softened)."""
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "ops" / "deploy.sh"
STEPS = ["released", "build", "sync", "bring the stack up", "admin-up", "migrate", "reload", "check accounts", "cron checkout", "seed", "clickthrough", "check_stack"]


def sh(*a, cwd=None, env=None):
	return subprocess.run(a, cwd=cwd, env=env, capture_output=True, text=True)


class TestPlan(unittest.TestCase):
	def test_the_plan_lists_every_step_in_order_and_runs_nothing(self):
		with tempfile.TemporaryDirectory() as d:
			(Path(d) / "docs").mkdir()
			(Path(d) / "docs" / "known-pitfalls.md").write_text("- **One** x\n- **Two** y\n")
			sh("git", "init", "-q", d)
			r = sh("bash", str(SCRIPT), "--plan", env={**os.environ, "ESTAVO_ROOT": d})
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertIn("2 entries", r.stdout)
		self.assertTrue(r.stdout.index("known pitfalls") < r.stdout.index("step 1"))
		at = [r.stdout.lower().index(s.lower()) for s in STEPS if s != "migrate"]
		self.assertEqual(at, sorted(at), "the steps are in the documented order")
		self.assertIn("PLAN-ONLY", r.stdout)

	def test_no_step_is_softened_in_the_script(self):
		text = SCRIPT.read_text()
		for bad in ("|| echo", "|| true", "set +e"):
			self.assertNotIn(bad, text)


class TestRun(unittest.TestCase):
	"""A fake checkout whose ops tools only record that they ran; one of them fails."""

	def run_deploy(self, fail=None, cron_behind=False):
		d = Path(tempfile.mkdtemp())
		self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(d)]))
		origin = d / "origin.git"
		sh("git", "init", "-q", "--bare", "-b", "main", str(origin))
		root = d / "root"
		sh("git", "clone", "-q", str(origin), str(root))
		(root / "ops").mkdir()
		(root / "docs").mkdir()
		(root / "docs" / "known-pitfalls.md").write_text("- **A** b\n")
		log = d / "log"
		for tool in ("build_image.sh", "stack.sh", "clickthrough.sh", "check_stack.sh", "tenant.py"):
			p = root / "ops" / tool
			p.write_text(textwrap.dedent(f"""\
				#!/usr/bin/env bash
				echo "{tool} $*" >> {log}
				[ "{fail or ''}" = "{tool} $1" ] && exit 1
				[ "{fail or ''}" = "{tool}" ] && exit 1
				exit 0
				"""))
			p.chmod(0o755)
		for c in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@estavo.example", "commit", "-q", "-m", "x"], ["push", "-q", "origin", "main"]):
			sh("git", *c, cwd=root)
		cron = d / "cron"
		sh("git", "clone", "-q", str(origin), str(cron))
		if cron_behind:
			(root / "ops" / "more").write_text("x")
			sh("git", "add", "-A", cwd=root)
			sh("git", "-c", "user.name=t", "-c", "user.email=t@estavo.example", "commit", "-q", "-m", "y", cwd=root)
			# the release moves on after the cron checkout fetches: simulate a cron checkout that cannot reach the release
			sh("git", "remote", "set-url", "origin", str(d / "nowhere.git"), cwd=cron)
			sh("git", "push", "-q", "origin", "main", cwd=root)
		env = {**os.environ, "ESTAVO_ROOT": str(root), "ESTAVO_CRON": str(cron), "ESTAVO_SITES": "a.example b.example", "ESTAVO_TENANTS": "t1"}
		r = sh("bash", str(SCRIPT), env=env)
		return r, (log.read_text() if log.exists() else "")

	def test_a_clean_run_finishes(self):
		r, log = self.run_deploy()
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		self.assertIn("DEPLOY-DONE", r.stdout)
		self.assertIn("admin-up", log)
		self.assertTrue(log.index("check_stack.sh") > log.index("clickthrough.sh"))

	def test_each_failing_step_fails_the_deploy_and_nothing_after_it_runs(self):
		for failing, later in (("stack.sh admin-up", "migrate"), ("stack.sh exec", "reload-map"), ("tenant.py", "clickthrough.sh"),
		                       ("clickthrough.sh", "check_stack.sh"), ("check_stack.sh", None)):
			with self.subTest(failing=failing):
				r, log = self.run_deploy(fail=failing)
				self.assertNotEqual(r.returncode, 0)
				self.assertIn("DEPLOY-FAILED", r.stdout)
				self.assertNotIn("DEPLOY-DONE", r.stdout)
				if later:
					self.assertNotIn(later, log)

	def test_a_cron_checkout_that_cannot_reach_the_release_fails_the_deploy(self):
		r, log = self.run_deploy(cron_behind=True)
		self.assertNotEqual(r.returncode, 0)
		self.assertNotIn("clickthrough.sh", log)
		self.assertNotIn("DEPLOY-DONE", r.stdout)

	def test_a_checkout_that_is_not_main_is_refused(self):
		r = sh("bash", str(SCRIPT), env={**os.environ, "ESTAVO_ROOT": "/nonexistent"})
		self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
	unittest.main()
