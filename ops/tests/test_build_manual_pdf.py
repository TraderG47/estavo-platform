"""The manual's PDF build (tools/build_manual_pdf.py): which chapters go in which book, the internal-terms check on the client-facing books, the
status markers, the footer and the missing-screenshot boxes. The rendering itself runs inside the stack image and is not exercised here."""
import pathlib
import sys
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
import build_manual_pdf as bm  # noqa: E402


class TestBooks(unittest.TestCase):
	def ids(self, name):
		return [cid for _, cid, _ in bm.chapters(bm.BOOKS[name])]

	def test_the_platform_manual_is_a0_to_a12_and_the_client_manual_b0_to_b13(self):
		self.assertEqual(self.ids("ESTAVO-Platform-Manual.pdf"), [f"A{n}" for n in range(13)])
		self.assertEqual(self.ids("ESTAVO-Client-Manual.pdf"), [f"B{n}" for n in range(14)])

	def test_the_resident_guide_is_b11_alone(self):
		self.assertEqual(self.ids("ESTAVO-Resident-Guide.pdf"), ["B11"])

	def test_no_client_facing_book_holds_a_platform_chapter(self):
		for name in ("ESTAVO-Client-Manual.pdf", "ESTAVO-Resident-Guide.pdf"):
			for path, cid, _ in bm.chapters(bm.BOOKS[name]):
				self.assertEqual((cid[0], path.parent.name), ("B", "client"))

	def test_the_covers_say_what_gabriel_asked(self):
		self.assertEqual((bm.BOOKS["ESTAVO-Platform-Manual.pdf"]["title"], bm.BOOKS["ESTAVO-Platform-Manual.pdf"]["subtitle"]), ("ESTAVO Platform Manual", "Flexsource internal"))
		self.assertEqual(bm.BOOKS["ESTAVO-Client-Manual.pdf"]["title"], "ESTAVO Client Manual")


class TestQuickStartCards(unittest.TestCase):
	ROLES = ["Estate Administrator", "Estate Office", "Finance Office", "Estate President", "Security Gate", "Landlord", "Renter"]
	BOOK = "ESTAVO-Quick-Start-Cards.pdf"

	def test_there_is_one_card_per_role_in_this_order(self):
		titles = [t for _, _, t in bm.chapters(bm.BOOKS[self.BOOK])]
		self.assertEqual(titles, ["Quick-start card: " + r for r in self.ROLES])

	def test_a_card_is_free_of_internal_terms_and_has_the_sections_a_reader_needs(self):
		banned = bm.banned_terms()
		for path, _, title in bm.chapters(bm.BOOKS[self.BOOK]):
			text = path.read_text()
			self.assertEqual(bm.internal_terms_in(text, banned), [], title)
			self.assertIn("Your daily tasks, step by step", text, title)
			self.assertIn("When something looks wrong", text, title)

	def test_the_cards_are_a_client_facing_book_with_its_own_builder(self):
		self.assertTrue(bm.BOOKS[self.BOOK]["check_terms"] and bm.BOOKS[self.BOOK]["cards"])


class TestTheInternalTermsCheck(unittest.TestCase):
	def test_it_trips_on_an_internal_term_and_not_on_plain_text(self):
		banned = bm.banned_terms()
		self.assertEqual(bm.internal_terms_in("Ask your System Manager to edit the DocType", banned), ["doctype", "system manager"])
		self.assertEqual(bm.internal_terms_in("Ask the estate office to add the unit.", banned), [])

	def test_every_client_facing_chapter_is_free_of_internal_terms_today(self):
		banned = bm.banned_terms()
		for name in ("ESTAVO-Client-Manual.pdf", "ESTAVO-Resident-Guide.pdf"):
			for path, cid, _ in bm.chapters(bm.BOOKS[name]):
				with self.subTest(chapter=cid):
					self.assertEqual(bm.internal_terms_in(path.read_text(), banned), [])


class TestThePieces(unittest.TestCase):
	def test_status_markers_keep_their_meaning(self):
		self.assertEqual(bm.status_class("Status: **Live**"), "live")
		self.assertEqual(bm.status_class("Status: **Built, off by default**"), "built")
		self.assertEqual(bm.status_class("Status: **Coming**"), "coming")
		self.assertEqual(bm.status_class("Status: **Live** (WhatsApp sending: **Coming**)"), "coming")

	def test_the_footer_names_the_commit_and_the_date(self):
		self.assertEqual(bm.footer_text("abc1234", "main", "2026-12-26"), "Built from main @ abc1234, 2026-12-26")

	def test_a_wide_table_is_found_and_a_narrow_one_is_not(self):
		wide = "| a | b | c | d | e | f | g | h |\n|---|---|---|---|---|---|---|---|\n| 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |\n"
		self.assertGreaterEqual(bm.widest_table(wide), bm.WIDE_COLUMNS)
		self.assertLess(bm.widest_table("| a | b |\n|---|---|\n| 1 | 2 |\n"), bm.WIDE_COLUMNS)

	def test_a_missing_screenshot_is_listed_and_gets_a_box_never_a_fake(self):
		a1 = REPO / "docs/manual/platform"
		text = (a1 / "01-access.md").read_text()
		missing = bm.missing_screenshots(text, a1)
		self.assertEqual(missing, [m for m in ("img/A-1-1.png", "img/A-1-2.png") if not (a1 / m).exists()])
		self.assertIn("Screenshot to come", bm.shot_box("img/A-1-1.png"))


if __name__ == "__main__":
	unittest.main()
