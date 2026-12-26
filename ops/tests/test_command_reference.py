"""The generated operator command reference (docs/manual/platform/12-command-reference.md) covers every ops tool and every subcommand of the
argparse tools, and the generator runs no tool that does not parse its own arguments."""
import pathlib
import sys
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
import gen_command_reference as gen  # noqa: E402


class TestReference(unittest.TestCase):
	def test_every_tool_and_script_has_a_section(self):
		text = gen.OUT.read_text()
		for path in sorted((REPO / "ops").glob("*.py")) + sorted((REPO / "ops").glob("*.sh")):
			if path.name in gen.SKIP:
				continue
			self.assertIn(f"## `ops/{path.name}`", text, f"{path.name}: run python3 tools/gen_command_reference.py")

	def test_every_subcommand_of_tenant_and_license_is_listed(self):
		text = gen.OUT.read_text()
		for tool in ("tenant.py", "license.py", "console.py", "backup.py"):
			for sub in gen.subcommands(gen.run_help(REPO / "ops" / tool)):
				self.assertIn(f"### `ops/{tool} {sub}`", text, f"{tool} {sub}: run python3 tools/gen_command_reference.py")

	def test_a_tool_without_argparse_is_never_run(self):
		self.assertNotIn("argparse", (REPO / "ops/mail.py").read_text())
		self.assertIn("Outgoing e-mail", gen.run_help(REPO / "ops/mail.py"))  # its docstring, not a run


if __name__ == "__main__":
	unittest.main()
