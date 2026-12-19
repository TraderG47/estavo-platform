"""The signed one-time Master link: minted by ops/master.py, verified by estate_ops/masterlink.py (no Frappe)."""
import base64
import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import master  # noqa: E402  (ops/master.py)
from estate_ops import masterlink  # noqa: E402
from estate_ops.licensing import core  # noqa: E402

SITE = "demo.example.com"
NOW = 1_800_000_000


class MasterLink(unittest.TestCase):
	def setUp(self):
		self.key = Ed25519PrivateKey.generate()
		self.keys = {"m1": core.public_key_b64(self.key)}

	def mint(self, **kw):
		args = dict(site=SITE, reason="support ticket 42", as_user=None, kid="m1", key=self.key, now=NOW)
		args.update(kw)
		return master.mint(**args)

	def test_valid_link(self):
		payload, token = self.mint(as_user="office@example.com")
		got = masterlink.verify_link(token, site=SITE, now=NOW + 10, keys=self.keys)
		self.assertEqual((got["as"], got["reason"], got["nonce"]), ("office@example.com", "support ticket 42", payload["nonce"]))
		self.assertEqual(got["exp"] - got["iat"], 60)

	def test_expired(self):
		_, token = self.mint()
		with self.assertRaisesRegex(masterlink.MasterLinkInvalid, "expired"):
			masterlink.verify_link(token, site=SITE, now=NOW + 61, keys=self.keys)

	def test_other_site(self):
		_, token = self.mint()
		with self.assertRaisesRegex(masterlink.MasterLinkInvalid, "another site"):
			masterlink.verify_link(token, site="other.example.com", now=NOW, keys=self.keys)

	def test_forged_and_edited(self):
		_, forged = self.mint(key=Ed25519PrivateKey.generate())
		_, token = self.mint()
		doc = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
		doc["payload"]["as"] = "president@example.com"
		edited = base64.urlsafe_b64encode(json.dumps(doc).encode()).decode()
		for t in (forged, edited, "garbage", ""):
			with self.subTest(t=t[:10]), self.assertRaises(masterlink.MasterLinkInvalid):
				masterlink.verify_link(t, site=SITE, now=NOW, keys=self.keys)

	def test_long_lived_link_refused(self):
		payload, _ = self.mint()
		payload = dict(payload, exp=payload["iat"] + 3600)
		sig = base64.b64encode(self.key.sign(core.canonical(payload))).decode()
		token = masterlink.encode_link({"payload": payload, "sig": sig})
		with self.assertRaises(masterlink.MasterLinkInvalid):
			masterlink.verify_link(token, site=SITE, now=NOW + 5, keys=self.keys)

	def test_reason_required(self):
		_, token = self.mint(reason="  ")
		with self.assertRaisesRegex(masterlink.MasterLinkInvalid, "reason"):
			masterlink.verify_link(token, site=SITE, now=NOW, keys=self.keys)


if __name__ == "__main__":
	unittest.main()
