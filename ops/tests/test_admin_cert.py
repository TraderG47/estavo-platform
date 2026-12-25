import datetime as dt
import pathlib
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
import admin_cert  # noqa: E402


def cert(end: dt.date):
	c = MagicMock()
	c.not_valid_after_utc = dt.datetime.combine(end, dt.time())
	c.fingerprint.return_value = bytes([0xC4, 0x74])
	return c


class TestAdminCert(unittest.TestCase):
	today = dt.date(2027, 12, 1)

	def test_no_alert_far_from_expiry(self):
		alert = MagicMock()
		st = admin_cert.check(30, self.today, cert(dt.date(2028, 1, 25)), alert)
		self.assertEqual((st["days_left"], st["sha256"]), (55, "C4:74"))
		alert.assert_not_called()

	def test_alert_within_30_days_once_per_certificate_key(self):
		alert = MagicMock()
		admin_cert.check(30, dt.date(2027, 12, 27), cert(dt.date(2028, 1, 25)), alert)
		key, subject, body = alert.call_args.args
		self.assertEqual(key, "admin-cert-2028-01-25")
		self.assertIn("expires soon", subject)

	def test_expired_says_so(self):
		alert = MagicMock()
		admin_cert.check(30, dt.date(2028, 2, 1), cert(dt.date(2028, 1, 25)), alert)
		self.assertIn("expired", alert.call_args.args[1])


if __name__ == "__main__":
	unittest.main()
