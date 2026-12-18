"""Time zone, gate confirmation panel, access code history (WhatsApp PDF + Desk report)."""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from estate_ops.access import gate, history, household, service
from estate_ops.access.test_access_codes import AccessTestBase, send
from estate_ops.patches import set_lagos_time_zone
from estate_ops.utils.address import unit_address
from estate_ops.utils.estate_test_fixtures import make_contact, unique_phone


class TestLagosTimeZone(AccessTestBase):
	def test_system_settings_are_nigerian(self):
		ss = frappe.get_single("System Settings")
		self.assertEqual(ss.time_zone, "Africa/Lagos")
		self.assertEqual(ss.country, "Nigeria")
		self.assertEqual(ss.date_format, "dd-mm-yyyy")
		self.assertEqual(frappe.db.get_default("currency"), "NGN")
		self.assertEqual(frappe.utils.get_system_timezone(), "Africa/Lagos")

	def test_displayed_expiry_is_lagos_time(self):
		reply = send(self.primary, self.customer, "CODE Tim 1h")
		expected = datetime.now(ZoneInfo("Africa/Lagos")) + timedelta(hours=1)
		candidates = {
			(expected + timedelta(minutes=d)).strftime("%-d %b, %-I:%M %p") for d in (-1, 0, 1)
		}
		shown = re.search(r"Valid until (\d+ \w+, \d+:\d\d [AP]M)", reply).group(1)
		self.assertIn(shown, candidates, f"{shown!r} is not Lagos time (expected ~{expected:%-d %b, %-I:%M %p})")

	def test_now_datetime_is_lagos_not_kolkata(self):
		lagos = datetime.now(ZoneInfo("Africa/Lagos")).replace(tzinfo=None)
		self.assertLess(abs((now_datetime() - lagos).total_seconds()), 120)

	def test_patch_conversion_keeps_the_same_instant(self):
		code = service.create_code(self.unit.name, "tz", issued_by="Administrator")
		frappe.db.set_value("Access Code", code.name, "valid_to", "2026-11-05 18:00:00")  # as stored under Kolkata
		set_lagos_time_zone._convert(ZoneInfo("Asia/Kolkata"), ZoneInfo("Africa/Lagos"))
		self.assertEqual(str(frappe.db.get_value("Access Code", code.name, "valid_to")), "2026-11-05 13:30:00")


class TestGateConfirmation(AccessTestBase):
	def test_check_in_returns_what_the_green_panel_shows(self):
		code = service.create_code(self.unit.name, "Plumbers", "Special", 1440, 4, issued_by="Administrator")
		frappe.set_user(self._user("Security Gate"))
		result = gate.check_in(code.code, headcount=3, gate="Main")
		self.assertTrue(result["ok"])
		self.assertEqual(
			(result["visitor"], result["unit"], result["admitted"], result["uses_remaining"], result["type"]),
			("Plumbers", unit_address(self.unit.name), 3, 1, "Special"),
		)
		self.assertRegex(result["entered_at"], r"^\d+ \w+ \d{4}, \d+:\d\d:\d\d [AP]M$")

	def test_gate_page_shows_recorded_panel_and_does_not_recheck(self):
		path = frappe.get_app_path("estate_ops", "www", "gate", "index.html")
		html = open(path).read()
		body = html[html.index("async function doCheckIn") : html.index('$("check").onclick')]
		self.assertIn("renderRecorded(r)", body)
		self.assertIn("resetForm()", body)
		self.assertNotIn("lookup(", body)  # no re-check of a now-used code -> no red "already used"
		self.assertIn("Entry recorded", html)
		self.assertIn("&#10003;", html)


class TestAccessHistory(AccessTestBase):
	def _history_scenario(self):
		"""A spread of final statuses across two requesters."""
		self.second = self._second_occupant()
		unit = frappe.get_doc("Unit", self.unit.name)
		for row in unit.occupants:
			row.can_generate_special_codes = 1
		unit.save()
		send(self.primary, self.customer, "CODE Used Visitor")
		used = max(self._codes(), key=lambda c: c.creation)
		send(self.primary, self.customer, "CODE Expired Visitor")
		expired = max(self._codes(), key=lambda c: c.creation)
		frappe.db.set_value("Access Code", expired.name, "valid_to", add_to_date(now_datetime(), minutes=-5))
		send(self.primary, self.customer, "CODE Cancelled Visitor")
		cancelled = max(self._codes(), key=lambda c: c.creation)
		frappe.db.set_value("Access Code", cancelled.name, {"status": "Cancelled", "cancel_reason": "Cancelled by staff"})
		send(self.primary, self.customer, "CODE Active Visitor")
		send(self.second, self.customer, "SPECIAL Second Group 4 2d")
		special = max(self._codes(), key=lambda c: c.creation)
		for name in ("Main", "North", "Side"):  # the server accepts only active gates of the estate
			if frappe.db.exists("Gate", name):
				frappe.db.set_value("Gate", name, {"company": self.company, "active": 1})
			else:
				frappe.get_doc({"doctype": "Gate", "gate_name": name, "company": self.company, "gate_type": "Physical", "active": 1}).insert(ignore_permissions=True)
		frappe.set_user(self._user("Security Gate"))
		gate.check_in(used.code, gate="North")
		gate.check_in(special.code, headcount=2, gate="Main", note="two")
		gate.check_in(special.code, headcount=1, gate="Side")
		frappe.set_user("Administrator")
		return used, expired, cancelled, special

	def test_period_parsing(self):
		self.assertEqual(history.parse_period_weeks(""), 1)
		for text, weeks in (("1w", 1), ("2W", 2), ("3w", 3), ("4w", 4)):
			self.assertEqual(history.parse_period_weeks(text), weeks)
		for bad in ("5w", "0w", "10d", "week", "-1w", "1"):
			self.assertIsNone(history.parse_period_weeks(bad), bad)

	def test_over_four_weeks_is_refused_with_a_hint(self):
		self.assertEqual(send(self.primary, self.customer, "CODES REPORT 5w"), history.PERIOD_HINT)
		self.assertIn("1w, 2w, 3w or 4w", history.PERIOD_HINT)

	def test_code_masking(self):
		self.assertEqual(history.mask_code("795353"), "79••53")
		self.assertEqual(history.mask_code("123456"), "12••56")

	def test_final_statuses_and_checkins(self):
		used, expired, cancelled, special = self._history_scenario()
		rows = {r["visitor"]: r for r in history.collect(unit=self.unit.name)}
		self.assertEqual(rows["Used Visitor"]["final_status"], "Used")
		self.assertEqual(rows["Expired Visitor"]["status_label"], "Expired (time)")  # still 'Active' in the DB
		self.assertEqual(rows["Cancelled Visitor"]["status_label"], "Cancelled (Cancelled by staff)")
		self.assertEqual(rows["Active Visitor"]["final_status"], "Still active")
		sp = rows["Second Group"]
		self.assertEqual((sp["code_type"], sp["max_uses"], sp["uses_count"]), ("Special", 4, 3))
		self.assertEqual([(u["gate"], u["headcount"]) for u in sp["checkins"]], [("Main", 2), ("Side", 1)])
		self.assertEqual(rows["Used Visitor"]["checkins"][0]["gate"], "North")
		self.assertEqual(rows["Used Visitor"]["created_by"], "Primary")
		self.assertEqual(history.summarise(list(rows.values()))["by_status"], {"Still active": 2, "Used": 1, "Expired": 1, "Cancelled": 1})

	def test_primary_gets_household_others_only_their_own(self):
		self._history_scenario()
		primary_rows = history.collect(unit=self.unit.name)
		second_rows = history.collect(unit=self.unit.name, requested_by=self.second.name)
		self.assertEqual(len(primary_rows), 5)
		self.assertEqual([r["visitor"] for r in second_rows], ["Second Group"])

	def test_whatsapp_report_returns_a_pdf_document_with_the_required_header(self):
		self._history_scenario()
		part = household.request_codes_report(self.primary.name, self.customer.name, "2w")
		self.assertEqual(part[0], "pdf")
		self.assertTrue(part[1].startswith(b"%PDF"))
		self.assertTrue(part[2].endswith(".pdf"))
		rows = history.collect(unit=self.unit.name)
		start, end = history.weeks_window(2)
		html = history.render_html(
			estate=self.company, unit=self.unit.name, requester="Primary", scope="all codes for the household",
			weeks=2, period_from=start, period_to=end, rows=rows,
		)
		for needle in (self.company, self.unit.name, "Primary", "Requested by", "Period", "Generated", "Lagos time",
		               "Expired (time)", "Cancelled", "Cancelled by staff", "Still active", "Check-ins (time", "Main \u00b7 2", "Side \u00b7 1"):
			self.assertIn(needle, html, needle)
		for r in rows:
			self.assertNotIn(r["code"], html)  # only the masked form is in the document
			self.assertIn(r["masked_code"], html)

	def test_non_primary_report_is_scoped_to_their_codes(self):
		self._history_scenario()
		part = household.request_codes_report(self.second.name, self.customer.name, "")
		self.assertEqual(part[0], "pdf")
		self.assertIn("1 code(s)", part[3])
		part = household.request_codes_report(self.primary.name, self.customer.name, "")
		self.assertIn("5 code(s)", part[3])

	def test_no_codes_means_a_message_not_a_pdf_and_no_rate_limit_use(self):
		for _i in range(7):
			self.assertIn("no access codes", household.request_codes_report(self.primary.name, self.customer.name, "1w"))

	def test_five_reports_a_day(self):
		send(self.primary, self.customer, "CODE Someone")
		for i in range(5):
			self.assertEqual(household.request_codes_report(self.primary.name, self.customer.name, "1w")[0], "pdf", i)
		sixth = household.request_codes_report(self.primary.name, self.customer.name, "1w")
		self.assertIn("up to 5 code reports a day", sixth)

	def test_help_lists_report_only_for_eligible(self):
		self.assertIn("CODES REPORT", send(self.primary, self.customer, "HELP"))
		outsider = self._second_occupant(can_generate_codes=0)
		self.assertNotIn("CODES REPORT", send(outsider, self.customer, "HELP"))
		self.assertIn("not authorised", send(outsider, self.customer, "CODES REPORT"))

	def test_report_command_forms(self):
		send(self.primary, self.customer, "CODE Someone")
		for text in ("CODES REPORT", "codes report 3w", None):
			from estate_ops.whatsapp import commands as _c
			if text is None:
				text = next(n for n, cid in _c.numbered_menu(self.primary.name, self.customer.name).items() if cid == "CODES_REPORT") + " 2w"
			_label, parts = _c.dispatch(self.primary.name, self.customer.name, text)
			self.assertEqual(parts[0][0], "pdf", text)


class TestAccessCodeHistoryDeskReport(AccessTestBase):
	def _run(self, user, **filters):
		from estate_ops.estate_ops.report.access_code_history.access_code_history import execute

		frappe.set_user(user)
		return execute(filters)

	def test_staff_can_pull_it_for_any_unit_with_filters(self):
		send(self.primary, self.customer, "CODE Alpha")
		service.create_code(self.unit.name, "Beta crew", "Special", 2880, 3, issued_by="Administrator")
		other_unit = __import__("estate_ops.utils.estate_test_fixtures", fromlist=["x"]).make_unit(self.company)
		service.create_code(other_unit.name, "Other unit visitor", issued_by="Administrator")
		office = self._user("Estate Office")

		columns, data, *_ = self._run(office, unit=self.unit.name)
		self.assertEqual(sorted(r["visitor"] for r in data), ["Alpha", "Beta crew"])
		self.assertIn("checkins_text", [c["fieldname"] for c in columns])
		self.assertEqual([r["visitor"] for r in self._run(office, unit=self.unit.name, code_type="Special")[1]], ["Beta crew"])
		self.assertEqual(len(self._run(office, unit=self.unit.name, status="Used")[1]), 0)
		self.assertEqual(len(self._run(office, unit=self.unit.name, status="Still active")[1]), 2)
		self.assertEqual(len(self._run(office, unit=self.unit.name, from_date="2000-01-01", to_date="2000-01-02")[1]), 0)
		self.assertTrue(all("••" in r["masked_code"] for r in data))

	def test_manager_and_system_manager_allowed_others_not(self):
		for role in ("Estate Administrator", "System Manager"):
			self._run(self._user(role))
		for role in ("Finance Office", "Security Gate"):
			with self.assertRaises(frappe.PermissionError):
				self._run(self._user(role))

	def test_report_is_registered_for_the_right_roles(self):
		roles = {r.role for r in frappe.get_doc("Report", "Access Code History").roles}
		self.assertEqual(roles, {"Estate Administrator", "Estate President", "Estate Office", "System Manager"})
		self.assertEqual(frappe.db.get_value("Report", "Access Code History", "ref_doctype"), "Access Code")


class TestReportPdfLayout(AccessTestBase):
	"""A4 landscape, small font, one table with a row per code, repeated header, page numbers."""

	def _fake_rows(self, n):
		now = now_datetime()
		rows = []
		for i in range(1, n + 1):
			special = i % 3 == 0
			status = ["Used", "Still active", "Expired", "Cancelled"][i % 4]
			checkins = [
				{"used_on": add_to_date(now, minutes=-i * 7 + k), "gate": "Main gate", "guard": "G", "headcount": k % 3 + 1, "note": ""}
				for k in range(4 if special else (1 if i % 2 else 0))
			]
			rows.append({
				"name": f"AC-{i}", "code": "123456", "masked_code": "12\u2022\u202256", "visitor": f"Visitor number {i} with a fairly long description",
				"code_type": "Special" if special else "Standard", "unit": "TEST-01", "company": "x", "created_by": "Test Occupant Two",
				"created_at": add_to_date(now, minutes=-i * 9), "validity": "3 days" if special else "1 hr",
				"valid_until": add_to_date(now, hours=i), "max_uses": 4 if special else 1, "uses_count": len(checkins),
				"final_status": status, "status_label": status, "cancel_reason": "Requester removed" if status == "Cancelled" else "",
				"checkins": checkins,
			})
		return rows

	def _pdf(self, rows):
		start, end = history.weeks_window(2)
		return history.build_pdf(
			estate="Kingsbay Estate", unit="TEST-01", requester="TEST Resident", scope="all codes for the household",
			weeks=2, period_from=start, period_to=end, rows=rows,
		)

	def test_landscape_a4_small_font_repeated_header_and_page_numbers(self):
		import collections
		import io

		import pdfplumber

		with pdfplumber.open(io.BytesIO(self._pdf(self._fake_rows(60)))) as pdf:
			pages = pdf.pages
			self.assertGreater(len(pages), 1)
			self.assertGreater(pages[0].width, pages[0].height)  # landscape
			self.assertAlmostEqual(pages[0].width, 842, delta=3)  # A4: 297 x 210 mm
			self.assertAlmostEqual(pages[0].height, 595, delta=3)
			sizes = collections.Counter(round(c["size"], 1) for p in pages for c in p.chars)
			body_size = sizes.most_common(1)[0][0]
			self.assertTrue(7.0 <= body_size <= 8.0, f"body font {body_size}pt")
			for number, page in enumerate(pages, 1):
				text = page.extract_text()
				self.assertIn("Check-ins (time", text, f"header row missing on page {number}")
				self.assertIn(f"Page {number} of {len(pages)}", text)

	def test_rows_are_not_split_across_pages(self):
		import io

		import pdfplumber

		rows = self._fake_rows(60)
		with pdfplumber.open(io.BytesIO(self._pdf(rows))) as pdf:
			page_of_number, page_of_status = {}, {}
			for number, page in enumerate(pdf.pages, 1):
				for line in page.extract_text().splitlines():
					m = re.match(r"^(\d+) 12", line)  # the "#" and masked code start of a row
					if m:
						page_of_number[int(m.group(1))] = number
			self.assertEqual(sorted(page_of_number), list(range(1, 61)))
			# every row's multi-line check-ins stay with it: its last check-in line is on the same page as its number
			for i, row in enumerate(rows, 1):
				if not row["checkins"]:
					continue
				last = history.checkin_lines(row)[-1]
				pages_with_last = [n for n, page in enumerate(pdf.pages, 1) if last in page.extract_text()]
				self.assertIn(page_of_number[i], pages_with_last, f"row {i} split across pages")

	def test_layout_contract_in_the_html(self):
		html = history.render_html(
			estate="E", unit="U", requester="R", scope="s", weeks=1, period_from=now_datetime(), period_to=now_datetime(),
			rows=self._fake_rows(4),
		)
		self.assertIn("table-header-group", html)  # header row repeats on every page
		self.assertIn("page-break-inside: avoid", html)
		self.assertEqual(history.PDF_OPTIONS["orientation"], "Landscape")
		self.assertEqual(history.PDF_OPTIONS["page-size"], "A4")
		self.assertEqual(history.PDF_OPTIONS["footer-center"], "Page [page] of [topage]")
		for heading in ("#", "Code", "Visitor", "Type", "Created by", "Created", "Validity", "Valid until", "Uses", "Check-ins", "Final status"):
			self.assertIn(f"<th>{heading}", html.replace("<th>Check-ins (time", "<th>Check-ins"))
		for klass in ("chip-Used", "chip-Still", "chip-Expired", "chip-Cancelled"):
			self.assertIn(klass, html)

	def test_dates_are_short_and_year_is_in_the_header(self):
		rows = self._fake_rows(2)
		html = history.render_html(
			estate="E", unit="U", requester="R", scope="s", weeks=1,
			period_from=now_datetime(), period_to=now_datetime(), rows=rows,
		)
		self.assertRegex(history.fmt(rows[0]["created_at"]), r"^\d{1,2} [A-Z][a-z]{2}, \d{1,2}:\d\d [AP]M$")
		self.assertIn(str(now_datetime().year), html.split("<table")[0])  # year only in the header block
		self.assertNotRegex(html.split("<tbody>")[1], rf"\b{now_datetime().year}\b")

	def test_uses_and_checkin_lines(self):
		row = self._fake_rows(3)[2]  # i=3: Special with 4 check-ins
		self.assertEqual(history.uses_text(row), "4/4")
		lines = history.checkin_lines(row)
		self.assertEqual(len(lines), 4)
		self.assertRegex(lines[0], r"^\d+ \w+, \d+:\d\d [AP]M \u00b7 Main gate \u00b7 \d \u00b7 G$")  # time, gate, people, guard

	def test_desk_report_columns_match_the_pdf(self):
		from estate_ops.estate_ops.report.access_code_history.access_code_history import execute

		columns, _data, *_ = execute({})
		labels = [c["label"] for c in columns]
		for pdf_col in ("#", "Code", "Visitor", "Type", "Created by", "Created", "Validity", "Valid until", "Uses (used/allowed)",
		                "Check-ins (time \u00b7 gate \u00b7 people \u00b7 guard)", "Final status"):
			self.assertIn(pdf_col, labels)
		order = [labels.index(c) for c in ("#", "Code", "Visitor", "Type", "Created by", "Created", "Validity", "Valid until", "Uses (used/allowed)", "Check-ins (time \u00b7 gate \u00b7 people \u00b7 guard)", "Final status")]
		self.assertEqual(order, sorted(order))
