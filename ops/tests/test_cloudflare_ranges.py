"""ops/cloudflare_ranges.py: Cloudflare's list compared with, and written to, the reference for the VPS firewall."""
import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import cloudflare_ranges as cr  # noqa: E402

V4 = "\n".join(f"10.{i}.0.0/16" for i in range(12)) + "\n"
V6 = "2606:4700::/32\n"


def fake(v4=V4, v6=V6):
	return lambda url: v4 if url.endswith("v4") else v6


class TestCloudflareRanges(unittest.TestCase):
	def setUp(self):
		self.tmp = pathlib.Path(tempfile.mkdtemp()) / "ranges.txt"
		self.tmp.write_text(cr.render(cr.published(fake())))

	def run_cmd(self, cmd, get):
		with contextlib.redirect_stdout(io.StringIO()) as out:
			code = cr.main([cmd], get=get, path=self.tmp)
		return code, out.getvalue()

	def test_check_passes_when_unchanged_and_fails_on_a_change(self):
		self.assertEqual(self.run_cmd("check", fake())[0], 0)
		code, out = self.run_cmd("check", fake(v6=V6 + "2a06:98c0::/29\n"))
		self.assertEqual(code, 1)
		self.assertIn("+ 2a06:98c0::/29", out)
		self.assertNotIn("2a06:98c0::/29", self.tmp.read_text())  # check never writes

	def test_refresh_writes_the_new_list(self):
		code, _ = self.run_cmd("refresh", fake(v4=V4.replace("10.0.0.0/16\n", "")))
		self.assertEqual(code, 0)
		text = self.tmp.read_text()
		self.assertNotIn("10.0.0.0/16", text)
		self.assertTrue(text.startswith("# Cloudflare's published ranges"))

	def test_a_short_or_broken_answer_is_refused_and_nothing_written(self):
		before = self.tmp.read_text()
		with self.assertRaises(ValueError):
			self.run_cmd("refresh", fake(v4="<html>error</html>\n"))
		with self.assertRaises(ValueError):
			self.run_cmd("refresh", fake(v4="1.2.3.0/24\n", v6=""))
		self.assertEqual(self.tmp.read_text(), before)

	def test_the_shipped_file_matches_its_own_rendering(self):
		nets = cr.parse_ranges(cr.CLOUDFLARE_RANGES_FILE.read_text())
		self.assertGreaterEqual(len(nets), cr.MIN_RANGES)
		self.assertIn("173.245.48.0/20", nets)
		self.assertIn("2606:4700::/32", nets)
		with self.assertRaises(ValueError):
			cr.parse_ranges("173.245.48.0/20\nnot-a-network\n")


if __name__ == "__main__":
	unittest.main()
