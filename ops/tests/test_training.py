"""Practice (training) sites: ops/training.py. The registry file it writes, what it refuses, and the commands' guards. The site-side check is
estate_ops/test_training.py; making a real site is exercised on the ops host, not here."""
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "ops"))
import registry  # noqa: E402
import tenant as tenant_cli  # noqa: E402
import training  # noqa: E402


class TestTheFile(unittest.TestCase):
	def setUp(self):
		self.d = tempfile.TemporaryDirectory()
		self.addCleanup(self.d.cleanup)
		self.dir = pathlib.Path(self.d.name)
		for f in (REPO / "ops/tenants").glob("*.yaml"):
			(self.dir / f.name).write_text(f.read_text())
		tenant_cli.new_client("acme-estate", "Acme Estate", "ACM", "estate", "acme.flexsourceltd.com", tenants_dir=self.dir)
		self.src = registry.load(self.dir)["acme-estate"]

	def test_it_makes_a_staging_test_payments_email_only_copy_linked_to_its_client(self):
		out = training.make_file(self.src, self.dir)
		t = registry.load(self.dir)["acme-estate-training"]
		self.assertEqual((out["site"], out["short_code"]), ("acme-estate-training.flexsourceltd.com", "ACMT"))
		self.assertEqual((t["staging"], t["training_of"], t["payments"]["environment"], t["whatsapp"]["phone_number_id"], t["tenant_type"]),
		                 (True, "acme-estate", "test", None, "estate"))
		self.assertFalse(t.get("licences"))  # provisioning signs a demo licence
		self.assertNotIn("netavo", t)

	def test_it_does_not_copy_anything_that_could_reach_a_person(self):
		text = (self.dir / "acme-estate.yaml").read_text()
		(self.dir / "acme-estate.yaml").write_text(text + "netavo:\n  connection_id: \"conn_acme\"\n")
		src = registry.load(self.dir)["acme-estate"]
		training.make_file(src, self.dir)
		self.assertNotIn("conn_acme", (self.dir / "acme-estate-training.yaml").read_text())

	def test_a_practice_site_cannot_be_copied_and_an_existing_one_is_not_overwritten(self):
		training.make_file(self.src, self.dir)
		with self.assertRaisesRegex(SystemExit, "already exists"):
			training.make_file(self.src, self.dir)
		with self.assertRaisesRegex(SystemExit, "practice site already"):
			training.make_file(registry.load(self.dir)["acme-estate-training"], self.dir)

	def test_a_client_id_too_long_for_the_suffix_is_refused_and_nothing_is_written(self):
		long_src = dict(self.src, id="a" * 24)
		before = sorted(p.name for p in self.dir.iterdir())
		with self.assertRaisesRegex(SystemExit, "22 characters"):
			training.make_file(long_src, self.dir)
		self.assertEqual(sorted(p.name for p in self.dir.iterdir()), before)

	def test_a_prefix_that_is_taken_falls_to_the_next_candidate(self):
		(self.dir / "blocker.yaml").write_text((self.dir / "acme-estate.yaml").read_text().replace("id: acme-estate", "id: blocker").replace("short_code: ACM", "short_code: ACMT").replace("Acme Estate", "Acme Tent").replace("acme.flexsourceltd.com", "blocker.flexsourceltd.com").replace("r2_prefix: acme-estate", "r2_prefix: blocker"))
		out = training.make_file(self.src, self.dir)
		self.assertEqual(out["short_code"], "ACTR")

	def test_the_registry_only_accepts_a_practice_site_that_is_staging_and_named_for_its_client(self):
		training.make_file(self.src, self.dir)
		p = self.dir / "acme-estate-training.yaml"
		p.write_text(p.read_text().replace("training_of: acme-estate", "training_of: other-client"))
		with self.assertRaisesRegex(registry.RegistryError, "practice site's id is"):
			registry.load(self.dir)
		p.write_text(p.read_text().replace("training_of: other-client", "training_of: acme-estate").replace("staging: true", "staging: false"))
		with self.assertRaises(registry.RegistryError):
			registry.load(self.dir)

	def test_the_nightly_backup_leaves_practice_sites_out(self):
		import backup

		self.assertIn("training_of", pathlib.Path(backup.__file__).read_text())


class TestTheGuards(unittest.TestCase):
	def test_reset_and_remove_refuse_a_client(self):
		with patch.object(registry, "load", return_value={"acme-estate": {"id": "acme-estate", "site_name": "acme.flexsourceltd.com"}}), \
		     patch.object(tenant_cli, "stack") as stack:
			with self.assertRaises(SystemExit):
				training.training_reset("acme-estate")
			with self.assertRaises(SystemExit):
				training.training_remove({"id": "acme-estate", "site_name": "acme.flexsourceltd.com"}, "acme.flexsourceltd.com")
			stack.assert_not_called()

	def test_remove_needs_the_full_site_name(self):
		t = {"id": "acme-estate-training", "site_name": "acme-estate-training.flexsourceltd.com", "training_of": "acme-estate"}
		with patch.object(tenant_cli, "stack") as stack:
			for bad in ("", "acme-estate-training", "acme.flexsourceltd.com"):
				with self.assertRaisesRegex(SystemExit, "full site name"):
					training.training_remove(t, bad)
			stack.assert_not_called()

	def test_remove_drops_only_the_named_site_and_its_file(self):
		d = tempfile.TemporaryDirectory()
		self.addCleanup(d.cleanup)
		path = pathlib.Path(d.name) / "acme-estate-training.yaml"
		path.write_text("id: x\n")
		t = {"id": "acme-estate-training", "site_name": "acme-estate-training.flexsourceltd.com", "training_of": "acme-estate"}
		with patch.object(tenant_cli, "stack", return_value="") as stack:
			out = training.training_remove(t, t["site_name"], tenants_dir=d.name)
		cmds = [" ".join(map(str, c.args)) for c in stack.call_args_list]
		self.assertTrue(any("drop-site acme-estate-training.flexsourceltd.com " in c and "--no-backup" in c for c in cmds))
		self.assertFalse(any("acme.flexsourceltd.com" in c.replace("acme-estate-training.flexsourceltd.com", "") for c in cmds))
		self.assertFalse(path.exists())
		self.assertIn("COMMIT", out["next"])

	def test_the_reset_unfreezes_the_site_even_when_it_fails(self):
		t = {"id": "acme-estate-training", "site_name": "acme-estate-training.flexsourceltd.com", "training_of": "acme-estate"}
		import restore

		calls = []
		with patch.object(registry, "load", return_value={t["id"]: t}), patch.object(tenant_cli, "stack", return_value="yes"), \
		     patch.object(restore, "maintenance", side_effect=lambda tid, state: calls.append(state)), \
		     patch.object(restore, "bench_restore", side_effect=SystemExit("restore failed")):
			with self.assertRaises(SystemExit):
				training.training_reset("acme-estate-training")
		self.assertEqual(calls, ["on", "off"])

	def test_the_reset_is_refused_without_a_reference_copy(self):
		t = {"id": "acme-estate-training", "site_name": "acme-estate-training.flexsourceltd.com", "training_of": "acme-estate"}
		import restore

		with patch.object(registry, "load", return_value={t["id"]: t}), patch.object(tenant_cli, "stack", return_value="no"), \
		     patch.object(restore, "maintenance") as freeze:
			with self.assertRaisesRegex(SystemExit, "no reference copy"):
				training.training_reset("acme-estate-training")
		freeze.assert_not_called()

	def test_a_dirty_audit_stops_the_reference_copy(self):
		def bench_execute(site, method, kw):
			return 'noise\n{"ok": false, "real_emails": 2}\n'

		with self.assertRaisesRegex(SystemExit, "could reach a real person"):
			training.audit("s.flexsourceltd.com", bench_execute, training.die)


if __name__ == "__main__":
	unittest.main()
