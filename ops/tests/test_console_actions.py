"""The console's action forms (estate_ops/console_actions.py) and the runner's allow-list (ops/runner.py) name the same actions and the same arguments."""
import pathlib
import sys
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "ops"))
sys.path.insert(0, str(REPO))
import runner  # noqa: E402
from estate_ops import console_actions  # noqa: E402


class TestFormsMatchTheRunner(unittest.TestCase):
	def test_the_same_actions(self):
		self.assertEqual(set(console_actions.FORMS), set(runner.ACTIONS))

	def test_the_same_arguments_for_each(self):
		for name, (_, _, validators, required, _) in runner.ACTIONS.items():
			names = [f["name"] for f in console_actions.FORMS[name]["fields"]]
			with self.subTest(action=name):
				self.assertEqual(sorted(names), sorted(validators))
				self.assertTrue(set(required) <= set(names))

	def test_the_actions_that_need_the_operators_own_code_are_the_same(self):
		self.assertEqual({n for n, f in console_actions.FORMS.items() if f.get("needs_code")}, set(runner.NEEDS_CODE))

	def test_the_setting_keys_are_the_same(self):
		self.assertEqual(tuple(console_actions.SETTING_KEYS), runner.SETTING_KEYS)

	def test_every_setting_the_runner_may_change_is_a_real_platform_setting(self):
		sys.path.insert(0, str(REPO / "services/hooks"))
		from estavo_hooks import platform_settings

		self.assertTrue(set(runner.SETTING_KEYS) <= set(platform_settings.KEYS))


if __name__ == "__main__":
	unittest.main()
