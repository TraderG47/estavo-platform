"""Every change made through ops/tenant.py records the host user who ran it, not the container's user ("frappe")."""
import getpass
import pathlib
import sys
import unittest
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "ops"))
import tenant  # noqa: E402


class TestWhoRanIt(unittest.TestCase):
	def test_the_hooks_cli_is_run_with_the_host_user_in_its_environment(self):
		with mock.patch.object(tenant, "stack", return_value="{}") as stack:
			tenant.hooks_cli("platform-setting", "bank_name", "x")
		argv = stack.call_args.args
		self.assertEqual(argv[:5], ("exec", "-T", "-e", f"ESTAVO_OPERATOR={getpass.getuser()}", "hooks"))

	def test_the_cli_takes_that_user_as_the_default_for_by(self):
		text = (REPO / "services/hooks/estavo_hooks/cli.py").read_text()
		self.assertIn('os.environ.get("ESTAVO_OPERATOR")', text)


if __name__ == "__main__":
	unittest.main()
