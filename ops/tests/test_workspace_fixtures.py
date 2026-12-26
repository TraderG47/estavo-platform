"""The desk's number cards and workspaces (fixtures) never point at something that is not there. A card whose method has been removed makes every
workspace that shows it fail to open (Squad's clearing card did, 26 Dec). Checked here without a bench: each card's method is looked up in the
source, each workspace's cards must exist in the fixtures, and nothing mentions Squad."""
import ast
import json
import pathlib
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
FIX = REPO / "estate_ops/fixtures"


def load(name):
	return json.loads((FIX / name).read_text())


def function_exists(dotted: str) -> bool:
	module, _, fn = dotted.rpartition(".")
	path = REPO / (module.replace(".", "/") + ".py")
	if not path.exists():
		return False
	return any(isinstance(n, ast.FunctionDef) and n.name == fn for n in ast.walk(ast.parse(path.read_text())))


class TestFixtures(unittest.TestCase):
	def test_every_number_card_method_exists_in_the_source(self):
		for card in load("number_card.json"):
			if card.get("method"):
				self.assertTrue(function_exists(card["method"]), f"{card['name']}: {card['method']} does not exist")

	def test_every_workspace_card_is_a_fixture_card(self):
		cards = {c["name"] for c in load("number_card.json")}
		for ws in load("workspace.json"):
			for row in ws.get("number_cards", []):
				self.assertIn(row["number_card_name"], cards, f"{ws['name']} shows {row['number_card_name']}, which is not defined")

	def test_every_workspace_card_is_also_in_its_content(self):
		for ws in load("workspace.json"):
			content = json.loads(ws["content"])
			named = {b["data"]["number_card_name"] for b in content if b.get("type") == "number_card"}
			self.assertEqual(named - {r["number_card_name"] for r in ws.get("number_cards", [])}, set(), ws["name"])

	def test_nothing_in_the_desk_fixtures_mentions_a_removed_provider(self):
		for name in ("number_card.json", "workspace.json"):
			text = (FIX / name).read_text().lower()
			for word in ("squad", "kingsbay"):
				self.assertNotIn(word, text, f"{name} mentions {word}")

	def test_the_dotted_method_check_itself_works(self):
		self.assertTrue(function_exists("estate_ops.utils.workspace_cards.units_in_grace"))
		self.assertFalse(function_exists("estate_ops.utils.workspace_cards.squad_clearing_balance"))
		self.assertFalse(function_exists("estate_ops.utils.no_such_module.f"))


if __name__ == "__main__":
	unittest.main()
