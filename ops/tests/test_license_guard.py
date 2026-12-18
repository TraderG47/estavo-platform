"""ops/license.py: a customer tenant is licensed only with --confirm and --requested-by; staging needs neither.
The guard runs before the signing key is opened."""
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import license as lic  # noqa: E402


def args(**kw):
	base = dict(confirm=False, requested_by=None)
	base.update(kw)
	return types.SimpleNamespace(**base)


class Guard(unittest.TestCase):
	def test_staging_needs_no_confirmation(self):
		a = args()
		lic.guard({"id": "demo-estate", "staging": True}, a, "issue")
		self.assertEqual(a.requested_by, "staging (automatic)")

	def test_customer_tenant_is_refused_without_confirm_and_requester(self):
		for a in (args(), args(confirm=True), args(requested_by="Gabriel")):
			with self.subTest(a=a), self.assertRaises(SystemExit) as cm, patch("sys.stderr"):
				lic.guard({"id": "lagoon-court", "staging": False}, a, "issue")
			self.assertEqual(cm.exception.code, 2)

	def test_customer_tenant_with_confirm_and_requester(self):
		a = args(confirm=True, requested_by="Gabriel")
		lic.guard({"id": "lagoon-court", "staging": False}, a, "renew")
		self.assertEqual(a.requested_by, "Gabriel")

	def test_refused_before_the_key_is_opened(self):
		with patch.object(lic, "tenant", return_value={"id": "lagoon-court", "staging": False}), \
				patch.object(lic, "load_key") as load_key, patch("sys.stderr"), self.assertRaises(SystemExit):
			lic.issue(args(tenant="lagoon-court", kid=None))
		load_key.assert_not_called()


if __name__ == "__main__":
	unittest.main()
