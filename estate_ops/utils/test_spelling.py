import os

from frappe.tests import IntegrationTestCase

import estate_ops

SKIP = {"kingsbay_estate_spelling.py", "test_spelling.py"}
EXTENSIONS = (".py", ".html", ".js", ".json", ".md", ".txt", ".csv")


class TestEstateSpelling(IntegrationTestCase):
	def test_the_estate_is_always_spelled_kingsbay_estate(self):
		root = os.path.dirname(estate_ops.__file__)
		offenders = []
		for folder, _dirs, files in os.walk(os.path.join(root, "..")):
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
				if "KingsBay" in text:
					offenders.append(path)
		self.assertEqual(offenders, [])
