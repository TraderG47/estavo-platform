"""The credential check_stack presents to the console's `reachable` endpoint: derived from the runner's key, good for this hour and the one before."""
import pathlib
import sys
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from estate_ops import runner_check  # noqa: E402

KEY = b"k" * 64
NOW = 1_800_000_000.0


class TestTheCheckCredential(unittest.TestCase):
	def test_the_right_key_this_hour_is_valid(self):
		self.assertTrue(runner_check.valid(KEY, runner_check.token(KEY, NOW), NOW))

	def test_the_previous_hour_is_still_valid_but_not_two_hours_old(self):
		old = runner_check.token(KEY, NOW - 3600)
		self.assertTrue(runner_check.valid(KEY, old, NOW))
		self.assertFalse(runner_check.valid(KEY, runner_check.token(KEY, NOW - 7200), NOW))

	def test_another_key_nothing_and_rubbish_are_refused(self):
		for given in (runner_check.token(b"x" * 64, NOW), "", None, "abc", "0" * 64):
			with self.subTest(given=given):
				self.assertFalse(runner_check.valid(KEY, given, NOW))

	def test_the_token_is_not_the_key_and_does_not_contain_it(self):
		t = runner_check.token(KEY, NOW)
		self.assertNotIn(KEY.decode(), t)
		self.assertEqual(len(t), 64)


if __name__ == "__main__":
	unittest.main()
