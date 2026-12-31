"""check_stack warns when a registry file has uncommitted changes; New client's last message says to commit it."""
import pathlib
import subprocess
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "ops/registry_dirty.sh"


def git(cwd, *args):
	subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True, capture_output=True)


class RegistryDirty(unittest.TestCase):
	def setUp(self):
		self.d = pathlib.Path(tempfile.mkdtemp())
		(self.d / "ops/tenants").mkdir(parents=True)
		(self.d / "ops/tenants/a.yaml").write_text("id: a\n")
		(self.d / "ops/platform.yaml").write_text("x: 1\n")
		(self.d / "README").write_text("r\n")
		git(self.d, "init", "-q")
		git(self.d, "add", ".")
		git(self.d, "commit", "-q", "-m", "x")

	def dirty(self):
		return subprocess.run([str(SCRIPT), str(self.d)], capture_output=True, text=True).stdout.split()

	def test_clean_registry_prints_nothing(self):
		(self.d / "README").write_text("changed\n")  # other files do not count
		self.assertEqual(self.dirty(), [])

	def test_a_changed_a_new_and_a_platform_file_are_each_listed(self):
		(self.d / "ops/tenants/a.yaml").write_text("id: a\nnetavo:\n  connection_id: x\n")
		(self.d / "ops/tenants/b.yaml").write_text("id: b\n")
		(self.d / "ops/platform.yaml").write_text("x: 2\n")
		self.assertEqual(sorted(self.dirty()), ["ops/platform.yaml", "ops/tenants/a.yaml", "ops/tenants/b.yaml"])

	def test_check_stack_warns_without_failing_and_new_client_says_commit(self):
		text = (REPO / "ops/check_stack.sh").read_text()
		self.assertIn('registry_dirty.sh', text)
		self.assertIn('warn "registry file(s) with uncommitted changes', text)
		self.assertNotIn('bad "registry file', text)
		self.assertIn("COMMIT ops/tenants/", (REPO / "ops/tenant.py").read_text())


if __name__ == "__main__":
	unittest.main()
