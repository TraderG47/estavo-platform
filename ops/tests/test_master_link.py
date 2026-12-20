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


class LinkAll(unittest.TestCase):
	"""ops/master.py link --all: one separate, logged link per active tenant on the bench."""

	def test_one_valid_link_per_active_tenant_each_logged(self):
		import tempfile
		from unittest import mock

		key = Ed25519PrivateKey.generate()
		tenants = {
			"a": {"id": "a", "site_name": "a.example.com", "bench": "billing-main", "status": "active"},
			"b": {"id": "b", "site_name": "b.example.com", "bench": "billing-main"},
			"c": {"id": "c", "site_name": "c.example.com", "bench": "billing-main", "status": "suspended"},
			"d": {"id": "d", "site_name": "d.example.com", "bench": "other-bench", "status": "active"},
		}
		with tempfile.TemporaryDirectory() as tmp, mock.patch.object(master, "STACK", pathlib.Path(tmp)), \
				mock.patch.object(master.registry, "load", return_value=tenants), \
				mock.patch.object(master, "load_key", return_value=("m1", key)), \
				mock.patch("builtins.print") as out:
			master.main(["link", "--all", "--reason", "staging walkthrough", "--lan"])
			log = [json.loads(x) for x in (pathlib.Path(tmp) / "master-actions.jsonl").read_text().splitlines()]
		lines = [c.args[0] for c in out.call_args_list if not c.kwargs.get("file")]
		self.assertEqual([x.split()[0] for x in lines], ["a", "b"])  # active, on this bench
		self.assertEqual([e["tenant"] for e in log], ["a", "b"])
		self.assertEqual(len({e["nonce"] for e in log}), 2)
		for line, site in zip(lines, ("a.example.com", "b.example.com")):
			url = line.split()[1]
			self.assertTrue(url.startswith(f"http://{site}:8042/api/method/estate_ops.master.enter?token="))
			token = url.split("token=")[1]
			payload = masterlink.verify_link(token, site=site, keys={"m1": core.public_key_b64(key)})
			self.assertEqual(payload["reason"], "staging walkthrough")
			with self.assertRaises(masterlink.MasterLinkInvalid):  # audience: never valid on another site
				masterlink.verify_link(token, site="a.example.com" if site != "a.example.com" else "b.example.com",
				                       keys={"m1": core.public_key_b64(key)})

	def test_a_reason_is_required(self):
		with self.assertRaises(SystemExit):
			master.main(["link", "--all", "--reason", " "])

	def links(self, env_text, *flags):
		import tempfile
		from unittest import mock

		key = Ed25519PrivateKey.generate()
		tenants = {"a": {"id": "a", "site_name": "a.example.com", "bench": "billing-main", "status": "active"}}
		with tempfile.TemporaryDirectory() as tmp, mock.patch.object(master, "STACK", pathlib.Path(tmp)), \
				mock.patch.object(master.registry, "load", return_value=tenants), mock.patch.object(master, "load_key", return_value=("m1", key)), \
				mock.patch("builtins.print") as out:
			if env_text is not None:
				(pathlib.Path(tmp) / ".env").write_text(env_text)
			master.main(["link", "--all", "--reason", "walkthrough", *flags])
		return [c.args[0] for c in out.call_args_list if not c.kwargs.get("file")][0].split()[1]

	def test_before_the_rules_are_on_links_keep_their_public_url(self):
		self.assertTrue(self.links(None).startswith("https://a.example.com/api/method/estate_ops.master.enter?token="))
		self.assertTrue(self.links("ESTAVO_ADMIN_ENFORCE=0\n").startswith("https://a.example.com/"))

	def test_once_the_rules_are_on_links_point_at_the_admin_channel_whatever_was_asked(self):
		env = "ESTAVO_ADMIN_ENFORCE=1\nESTAVO_ADMIN_PORT=8044\n"
		for flags in ((), ("--lan",)):
			with self.subTest(flags=flags):
				self.assertTrue(self.links(env, *flags).startswith("https://a.admin.flexsource.internal:8044/api/method/estate_ops.master.enter?token="))

	def test_the_admin_flag_points_there_before_the_rules_are_on(self):
		self.assertTrue(self.links("ESTAVO_ADMIN_PORT=9444\n", "--admin").startswith("https://a.admin.flexsource.internal:9444/"))


if __name__ == "__main__":
	unittest.main()
