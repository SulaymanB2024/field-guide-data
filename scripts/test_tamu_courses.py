import unittest
from tamu_courses import parse

URL = "https://catalog.tamu.edu/undergraduate/course-descriptions/test/"
A = "TEST\xa0101/DEMO\xa0101 Survey Credit 1.5. \n1.5 Lecture Hours. Prerequisite: TEST\xa0100 or consent."
B = "TEST\xa0201 Seminar Credits 0 to 4. \n\n\n4 Other Hours. Study abroad."
P = "🧩 TEST\xa0888 Example Status Archives TEST - Testing (TEST) "
F = " © 2026-2027 Texas A&M University College Station, Texas 77843 Web Accessibility"
BODY = P + A + " " + B + F


class Tests(unittest.TestCase):
    def test_offsets_and_crosslist(self):
        a, b = parse(URL, BODY)
        self.assertEqual([a["course_code"], b["course_code"]], ["TEST 101", "TEST 201"])
        self.assertEqual(a["title"], "Survey")
        for row, original in [(a, A), (b, B)]:
            self.assertEqual(row["excerpt"], original)
            self.assertEqual(BODY[row["start"] : row["end"]], original)
            self.assertEqual(row["catalog_year"], "2026-2027")

    def test_fractional_range(self):
        r = parse(URL.replace("undergraduate", "graduate"), BODY.replace("0 to 4", "0.5-1"))
        self.assertEqual(r[-1]["credits_text"], "Credits 0.5-1.")
        self.assertEqual(r[0]["level"], "graduate")

    def test_wrong_source(self):
        for url in [
            URL + "?x",
            URL.replace("test", "nope"),
            URL.replace("undergraduate", "archives/2020-2021/undergraduate"),
            URL + ".pdf",
        ]:
            self.assertEqual(parse(url, BODY), [])

    def test_incomplete_or_unknown(self):
        for body in [
            "",
            BODY[: -len(F)],
            BODY + F,
            BODY.replace("2027", "2029"),
            BODY.replace(P, ""),
            BODY.replace("0 to 4", "0 ???"),
            BODY.replace("TEST\xa0201", "DEMO\xa0201"),
        ]:
            self.assertEqual(parse(URL, body), [])

    def test_missing_credit_heading(self):
        for position in [" " + B, F]:
            partial = BODY.replace(position, " TEST\xa0120 Missing Credits. Text." + position)
            self.assertEqual(parse(URL, partial), [])

    def test_compact_heading(self):
        for gap in ["-", "- ", " - "]:
            self.assertEqual(len(parse(URL, BODY.replace("TEST - Testing", "TEST" + gap + "Testing"))), 2)

    def test_no_hours_zero_credit(self):
        text = BODY.replace("Credit 1.5. \n1.5 Lecture Hours.", "Credits 0.")
        a, b = parse(URL, text)
        self.assertTrue(a["excerpt"].endswith("or consent."))
        self.assertEqual(a["credits_text"], "Credits 0.")
        self.assertEqual(b["excerpt"], B)

    def test_omit_empty_stub(self):
        for token in [A, B]:
            body = BODY.replace(token, "TEST\xa0001 Credits 0. " + token)
            self.assertEqual([r["excerpt"] for r in parse(URL, body)], [A, B])

    def test_law_four_digit(self):
        url = URL.replace("/test/", "/law/")
        body = (
            BODY.replace("TEST", "LAW")
            .replace("LAW\xa0101", "LAW\xa07001")
            .replace("DEMO\xa0101", "LAW\xa07002")
        )
        self.assertEqual([r["course_code"] for r in parse(url, body)], ["LAW 7001", "LAW 201"])
        self.assertEqual(parse(URL, BODY.replace("TEST\xa0101", "TEST\xa07001")), [])

    def test_empty_page(self):
        self.assertEqual(parse(URL, P + F), [])

    def test_law_with_suffix(self):
        url = URL.replace("/test/", "/law/")
        law_body = BODY.replace("TEST", "LAW").replace("LAW\xa0101", "LAW\xa07383S")
        self.assertEqual(parse(url, law_body)[0]["course_code"], "LAW 7383S")

    def test_cross_listing_identity(self):
        reversed_list = BODY.replace("TEST\xa0101/DEMO\xa0101", "DEMO\xa0101/TEST\xa0101")
        self.assertEqual(parse(URL, reversed_list), [])
