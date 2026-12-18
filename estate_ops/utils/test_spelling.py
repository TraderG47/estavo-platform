"""Spec section 7 (generic release): nothing the app ships names the estate it was forked from. The rendered pages
and every file under /assets are checked through a site's own Host by ops/check_generic.sh."""

import os

from frappe.tests import IntegrationTestCase

import estate_ops
from estate_ops.utils.forked_names import PATTERN as FORBIDDEN

# The two migration patches name the old values so that sites provisioned before phase 4 are renamed; forked_names
# holds the pattern itself.
SKIP = {"generic_service_users.py", "generic_workspace.py", "forked_names.py"}
EXTENSIONS = (".py", ".html", ".js", ".json", ".md", ".txt", ".csv", ".css", ".svg")


class TestGenericRelease(IntegrationTestCase):
	def test_no_shipped_file_names_the_forked_estate(self):
		root = os.path.dirname(estate_ops.__file__)
		offenders = []
		for folder, _dirs, files in os.walk(root):
			if any(part in folder for part in (".git", "node_modules", "__pycache__")):
				continue
			for name in files:
				if name in SKIP or not name.endswith(EXTENSIONS):
					continue
				path = os.path.join(folder, name)
				try:
					text = open(path, encoding="utf-8").read()
				except (UnicodeDecodeError, OSError):
					continue
				for n, line in enumerate(text.splitlines(), 1):
					if FORBIDDEN.search(line):
						offenders.append(f"{os.path.relpath(path, root)}:{n}")
		self.assertEqual(offenders, [])
