"""The admin channel's host side (spec 4.3): the admin hostnames from the registry, and ops/stack.sh sync's secret, nginx line and
refusal of a wildcard bind. The nginx behaviour itself is checked by ops/check_admin_nginx.sh (needs docker)."""
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import registry  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[2]
TENANTS = {
	"alpha": {"bench": "b1", "site_name": "alpha.example.com", "status": "active", "extra_domains": ["www.alpha.example.com"]},
	"beta": {"bench": "b1", "site_name": "beta.example.com", "status": "active", "extra_domains": []},
	"gone": {"bench": "b1", "site_name": "gone.example.com", "status": "suspended", "extra_domains": []},
	"other": {"bench": "b2", "site_name": "other.example.com", "status": "active", "extra_domains": []},
}


class TestAdminSiteMap(unittest.TestCase):
	def test_only_admin_hostnames_of_active_tenants_on_this_bench(self):
		text = registry.admin_site_map(TENANTS, "b1")
		self.assertIn("alpha.admin.flexsource.internal\talpha.example.com;", text)
		self.assertIn("beta.admin.flexsource.internal\tbeta.example.com;", text)
		for absent in ("gone.", "other.", "www.alpha", "alpha.example.com\talpha.example.com"):
			self.assertNotIn(absent, text.replace("alpha.example.com;", ""))
		self.assertIn('default "";', text)  # an unknown Host is a 404

	def test_a_public_domain_is_never_in_the_admin_map(self):
		lines = [l for l in registry.admin_site_map(TENANTS, "b1").splitlines() if l.startswith("\t") and "default" not in l]
		self.assertEqual(len(lines), 2)
		self.assertTrue(all(l.split()[0].endswith(".admin.flexsource.internal") for l in lines))


class TestStackSync(unittest.TestCase):
	def setUp(self):
		self.tmp = pathlib.Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.tmp)
		self.stack = self.tmp / "stack"
		self.stack.mkdir()

	def sync(self, bind="10.100.56.12"):
		(self.stack / ".env").write_text(f"ESTAVO_STACK={self.stack}\nESTAVO_BENCH=billing-main\nESTAVO_ADMIN_BIND={bind}\n")
		env = dict(os.environ, ESTAVO_STACK=str(self.stack), HOME=str(self.tmp))
		return subprocess.run([str(REPO / "ops/stack.sh"), "sync"], capture_output=True, text=True, env=env)

	def test_sync_creates_the_secret_the_nginx_line_and_the_admin_map(self):
		r = self.sync()
		self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
		secret = (self.stack / "secrets/admin-channel").read_text()
		self.assertEqual(len(secret), 40)
		self.assertEqual(stat.S_IMODE((self.stack / "secrets/admin-channel").stat().st_mode), 0o600)
		line = (self.stack / "secrets/admin-nginx/channel.conf").read_text()
		self.assertEqual(line, f'proxy_set_header X-Estavo-Channel "{secret}";\n')
		self.assertEqual(stat.S_IMODE((self.stack / "secrets/admin-nginx/channel.conf").stat().st_mode), 0o600)
		self.assertNotIn(secret, r.stdout + r.stderr)  # never printed
		admin_map = (self.stack / "generated/admin-site-map.conf").read_text()
		self.assertIn(".admin.flexsource.internal", admin_map)
		for public in (self.stack / "generated/site-map.conf").read_text().splitlines():
			self.assertNotIn(secret, public)
		self.assertNotIn(secret, (self.stack / "generated/site-map.conf").read_text())  # the public frontend's folder never holds it

	def test_the_secret_is_kept_across_syncs(self):
		self.sync()
		first = (self.stack / "secrets/admin-channel").read_text()
		self.assertEqual(self.sync().returncode, 0)
		self.assertEqual((self.stack / "secrets/admin-channel").read_text(), first)

	def run_stack(self, *args, bind="127.0.0.1"):
		self.sync(bind)
		env = dict(os.environ, ESTAVO_STACK=str(self.stack), HOME=str(self.tmp))
		return subprocess.run([str(REPO / "ops/stack.sh"), *args], capture_output=True, text=True, env=env)

	def test_the_self_signed_certificate_is_loopback_only_and_never_replaces_a_real_one(self):
		tls = self.stack / "secrets/admin-tls"
		r = self.run_stack("admin-selfsign", bind="10.100.56.12")
		self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
		self.assertFalse((tls / "admin.crt").exists())
		r = self.run_stack("admin-selfsign")
		self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		self.assertTrue((tls / "admin.crt").exists() and (tls / "admin.crt.selfsigned").exists())
		self.assertEqual(stat.S_IMODE((tls / "admin.key").stat().st_mode), 0o600)
		self.assertNotIn("PRIVATE KEY", r.stdout + r.stderr)
		r = self.run_stack("admin-up", bind="10.100.56.12")  # on a real address the temporary certificate is refused
		self.assertEqual(r.returncode, 3)
		self.assertIn("temporary self-signed", r.stdout)
		self.assertEqual(self.run_stack("admin-selfsign", "remove").returncode, 0)
		self.assertFalse((tls / "admin.crt").exists())
		(tls / "admin.crt").write_text("a real certificate\n")  # a real one is never overwritten
		r = self.run_stack("admin-selfsign")
		self.assertEqual(r.returncode, 3)
		self.assertEqual((tls / "admin.crt").read_text(), "a real certificate\n")

	def test_a_wildcard_bind_is_refused(self):
		for bind in ("0.0.0.0", "::", "[::]", "*"):
			with self.subTest(bind=bind):
				r = self.sync(bind)
				self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
				self.assertIn("never a wildcard", r.stdout)

	def test_the_compose_file_cannot_start_the_admin_frontend_without_a_bind(self):
		text = (REPO / "ops/stack/compose.yaml").read_text()
		block = text[text.index("  frontend-admin:"):text.index("  websocket:")]
		self.assertIn("profiles: [admin]", block)  # a plain `up -d` never starts it
		self.assertIn("${ESTAVO_ADMIN_BIND:-127.0.0.1}", block)  # never empty and never a wildcard by default (compose reads every service, profile or not)
		self.assertNotIn("0.0.0.0", block)
		self.assertIn("admin-nginx:/etc/nginx/estavo-secret", block)
		public = text[text.index("  frontend:"):text.index("  frontend-admin:")]
		self.assertNotIn("admin-nginx", public)  # the public frontend never mounts the secret
		self.assertNotIn("admin-channel", public)

	@unittest.skipUnless(shutil.which("docker"), "docker is not installed")
	def test_compose_accepts_the_file_with_and_without_the_admin_address(self):
		"""A compose error here breaks every `ops/stack.sh` command (20 Dec: a colon in an error text did), so parse it for real."""
		import json

		base = dict(os.environ, ESTAVO_STACK="/tmp/estavo-stack-test", ESTAVO_HTTP_PORT="8042", ESTAVO_HOOKS_PORT="8043", ESTAVO_IMAGE="img:test")
		for admin_bind, expected in (("", "127.0.0.1"), ("10.100.56.12", "10.100.56.12")):
			with self.subTest(admin_bind=admin_bind):
				env = dict(base, ESTAVO_ADMIN_BIND=admin_bind)
				r = subprocess.run(["docker", "compose", "--profile", "admin", "-f", str(REPO / "ops/stack/compose.yaml"), "config", "--format", "json"],
				                   capture_output=True, text=True, env=env)
				self.assertEqual(r.returncode, 0, r.stderr)
				ports = json.loads(r.stdout)["services"]["frontend-admin"]["ports"]
				self.assertEqual([(p["host_ip"], p["published"], p["target"]) for p in ports], [(expected, "8044", 8443)])

	def test_the_public_template_clears_the_header_in_every_proxy_location(self):
		text = (REPO / "ops/stack/nginx/frappe.conf.template").read_text()
		self.assertEqual(text.count('proxy_set_header X-Estavo-Channel "";'), text.count("proxy_pass"))
		admin = (REPO / "ops/stack/nginx/frappe-admin.conf.template").read_text()
		self.assertEqual(admin.count("include /etc/nginx/estavo-secret/channel.conf;"), admin.count("proxy_pass"))


if __name__ == "__main__":
	unittest.main()
