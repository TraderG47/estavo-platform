"""The nightly backup's alert (Gabriel, 26 Dec): a failed backup, or one that was made but not uploaded, e-mails alerts@."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import backup  # noqa: E402


class TestBackupAlert(unittest.TestCase):
	def test_a_clean_night_says_nothing(self):
		self.assertIsNone(backup.backup_alert([], []))

	def test_a_failed_backup_is_named_with_its_reason(self):
		subject, body = backup.backup_alert(["alpha"], [], {"alpha": "bench backup failed"})
		self.assertIn("needs attention", subject)
		self.assertIn("alpha", body)
		self.assertIn("bench backup failed", body)

	def test_a_backup_that_was_not_uploaded_is_flagged(self):
		subject, body = backup.backup_alert([], ["hooks"])
		self.assertIn("NOT uploaded", body)
		self.assertIn("hooks", body)


if __name__ == "__main__":
	unittest.main()
