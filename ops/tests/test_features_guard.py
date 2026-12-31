"""A feature with a `blocked` reason cannot be granted (NETAVO release 1 is assigned to no client until release 1b is merged)."""
import pathlib
import sys
import types
import unittest
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "ops"))

import features  # noqa: E402
from estate_ops.feature_list import FEATURES  # noqa: E402


class BlockedFeature(unittest.TestCase):
	def args(self, *keys):
		return types.SimpleNamespace(tenant="t", keys=list(keys), confirm=True, requested_by="test")

	def test_a_blocked_feature_is_refused_and_nothing_is_signed(self):
		t = {"id": "t", "tenant_type": "estate", "site_name": "t.example", "bench": "b"}
		fake = {**FEATURES, "isp_netavo": {**FEATURES["isp_netavo"], "blocked": "not yet"}}
		with mock.patch.object(features, "FEATURES", fake), mock.patch.object(features, "tenant", return_value=t), mock.patch.object(features, "sign") as sign:
			with self.assertRaises(SystemExit):
				features.change(self.args("isp_netavo", "levies"), True)
			sign.assert_not_called()

	def test_revoking_a_blocked_feature_is_still_allowed(self):
		t = {"id": "t", "tenant_type": "estate", "site_name": "t.example", "bench": "b"}
		fake = {**FEATURES, "isp_netavo": {**FEATURES["isp_netavo"], "blocked": "not yet"}}
		with mock.patch.object(features, "FEATURES", fake), mock.patch.object(features, "tenant", return_value=t), \
		     mock.patch.object(features, "current", return_value=["levies", "isp_netavo"]), mock.patch.object(features, "sign") as sign, \
		     mock.patch.object(features, "registry_bench", return_value="other"):
			features.change(self.args("isp_netavo"), False)
			sign.assert_called_once()


if __name__ == "__main__":
	unittest.main()
