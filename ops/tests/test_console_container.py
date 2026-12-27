"""The console has its own container (console v2, spec 4.2): the ops runner's signing key and socket are mounted there and nowhere else, and the admin
frontend sends only the console site to it."""
import pathlib
import re
import sys
import unittest

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "ops"))
sys.path.insert(0, str(REPO))
import registry  # noqa: E402
import runner  # noqa: E402

CONSOLE_SRC = (REPO / "estate_ops/console_runner.py").read_text()  # no Frappe in the ops tests: read the constants from the source
KEY_FILE = re.search(r'^KEY_FILE = "([^"]+)"', CONSOLE_SRC, re.M).group(1)
SOCKET = re.search(r'^SOCKET = "([^"]+)"', CONSOLE_SRC, re.M).group(1)
COMPOSE = yaml.safe_load((REPO / "ops/stack/compose.yaml").read_text())
SERVICES = COMPOSE["services"]


def mounts(service: dict) -> list:
	out = []
	for v in service.get("volumes", []):
		out.append(f"{v['source']}:{v['target']}" if isinstance(v, dict) else v)
	return out


class TestKeyAndSocketOnlyInTheConsoleContainer(unittest.TestCase):
	def test_the_console_has_a_container_of_its_own(self):
		self.assertIn("backend-console", SERVICES)

	def test_the_key_folder_and_the_socket_are_mounted_in_the_console_container_only(self):
		for name, service in SERVICES.items():
			text = " ".join(mounts(service))
			with self.subTest(service=name):
				if name == "backend-console":
					self.assertIn("secrets/runner", text)
					self.assertIn("/run/estavo-runner", text)
				else:
					self.assertNotIn("secrets/runner", text)
					self.assertNotIn("estavo-runner", text)
					self.assertNotIn("/run}", text)  # the socket's folder (${ESTAVO_STACK}/run)

	def test_the_key_is_read_only_there_and_a_missing_folder_is_never_created_as_root(self):
		key = next(v for v in SERVICES["backend-console"]["volumes"] if isinstance(v, dict) and "secrets/runner" in v["source"])
		self.assertTrue(key["read_only"])
		self.assertFalse(key["bind"]["create_host_path"])

	def test_the_console_container_does_not_get_the_per_site_admin_passwords(self):
		self.assertNotIn("estavo-secrets", " ".join(mounts(SERVICES["backend-console"])))

	def test_the_paths_the_console_code_reads_are_the_mount_targets(self):
		targets = {v["target"] for v in SERVICES["backend-console"]["volumes"] if isinstance(v, dict)}
		self.assertEqual(str(pathlib.Path(KEY_FILE).parent), next(t for t in targets if "key" in t))
		self.assertEqual(str(pathlib.Path(SOCKET).parent), next(t for t in targets if t.endswith("estavo-runner")))

	def test_the_runner_on_the_host_writes_the_key_where_the_container_reads_it(self):
		self.assertEqual(runner.KEY_FILE.parent.name, "runner")
		self.assertEqual(runner.KEY_FILE.parent.parent.name, "secrets")
		self.assertEqual(runner.KEY_FILE.name, pathlib.Path(KEY_FILE).name)
		self.assertEqual(runner.SOCKET.parent.name, "run")

	def test_the_stack_script_makes_the_folders_before_the_containers_start(self):
		text = (REPO / "ops/stack.sh").read_text()
		self.assertRegex(text, r'mkdir -p [^\n]*"\$STACK/secrets/runner"')
		self.assertIn('chmod 700 "$STACK/run" "$STACK/secrets/runner"', text)


class TestOnlyTheConsoleSiteGoesToIt(unittest.TestCase):
	TENANTS = {"alpha": {"bench": "b1", "site_name": "alpha.example.com", "extra_domains": [], "status": "active"}}

	def test_the_generated_map_sends_the_console_to_it_and_everything_else_to_the_shared_backend(self):
		text = registry.admin_site_map(self.TENANTS, "b1", console_site="master.admin.flexsource.internal")
		self.assertIn("default backend-server;", text)
		self.assertIn("master.admin.flexsource.internal\tconsole-server;", text)
		self.assertEqual(text.count("console-server"), 1)

	def test_without_a_console_everything_goes_to_the_shared_backend(self):
		self.assertNotIn("console-server", registry.admin_site_map(self.TENANTS, "b1"))

	def test_the_admin_frontend_routes_by_that_map_and_the_public_one_never_knows_the_console_backend(self):
		admin = (REPO / "ops/stack/nginx/frappe-admin.conf.template").read_text()
		self.assertRegex(admin, r"upstream console-server \{\s*server backend-console:8000")
		self.assertIn("proxy_pass  http://$estavo_backend;", admin)
		self.assertNotIn("backend-server;", admin.split("@webserver")[1])
		self.assertNotIn("console-server", (REPO / "ops/stack/nginx/frappe.conf.template").read_text())

	def test_the_public_site_map_never_names_the_console(self):
		self.assertNotIn("master.", registry.site_map(self.TENANTS, "b1"))


if __name__ == "__main__":
	unittest.main()
