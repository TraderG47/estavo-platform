"""B2 (docs/manual/client/02-settings.md) is generated from the Estate Settings DocType and docs/manual/client/settings-guide.yaml. Every field is
placed, no internal term reaches the client's text, nothing is cut short, and the committed page is the generator's output."""
import pathlib
import re
import sys
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
import gen_settings_reference as gen  # noqa: E402

try:
	import yaml  # noqa: F401
	HAVE = gen.TEMPLATES.exists() and gen.GUIDE.exists()
except ImportError:
	HAVE = False


@unittest.skipUnless(HAVE, "needs the guide, PyYAML and the WhatsApp template source")
class TestSettingsReference(unittest.TestCase):
	def test_every_field_is_placed_and_the_page_builds(self):
		text = gen.build()
		self.assertIn("## Appendix: the WhatsApp messages", text)
		self.assertGreater(text.count("\n| "), 100)

	def test_no_internal_term_in_the_page(self):
		text = gen.build().lower()
		for word in gen.BANNED:
			self.assertNotIn(word, text, word)

	def test_nothing_is_cut_short(self):
		import yaml

		guide = yaml.safe_load(gen.GUIDE.read_text())
		for g in guide["groups"]:
			for name, info in g["fields"].items():
				effect = " ".join(info["effect"].split())
				self.assertRegex(effect, r"[.)\"?]$", f"{name}: the text must end like a sentence")
				self.assertNotIn("...", effect.replace("\"Are you ...?\"", ""), name)

	def test_the_committed_page_is_the_generators_output(self):
		self.assertEqual(gen.OUT.read_text(), gen.build(), "run python3 tools/gen_settings_reference.py")

	def test_a_field_the_guide_lacks_is_refused(self):
		import json
		import tempfile

		d = json.loads(gen.DOCTYPE.read_text())
		d["fields"].append({"fieldname": "a_new_unplaced_field", "fieldtype": "Check", "label": "New"})
		with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
			json.dump(d, f)
		with self.assertRaises(SystemExit) as cm:
			gen.build(pathlib.Path(f.name))
		self.assertIn("a_new_unplaced_field", str(cm.exception))

	def test_the_lawma_default_says_off_for_a_new_estate(self):
		text = gen.build()
		row = next(l for l in text.splitlines() if l.startswith("| LAWMA enabled"))
		self.assertIn("Off for a newly provisioned estate", row)


if __name__ == "__main__":
	unittest.main()
