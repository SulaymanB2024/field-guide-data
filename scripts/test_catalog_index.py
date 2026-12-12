"""Exercise a synthetic local collector with no network or service dependencies."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

import catalog_index as c

URL = "https://catalog.utexas.edu/courses/t_s/"
TOP = "☀ Catalogs › Courses › Test Studies (T S) Test Studies (T S) "
END = " Our mission is to create, maintain, certify, and protect University records."
GRADE = "Grading: Student Option Repeatable for credit: No"
FIRST = (
    "T S 301A, 401A Introduction 3-4 Hours 3,4 Lecture Hours 0 Lab Hours "
    "Pre/Corequisites: T S 201 and T S 202 or permission. Restrictions: Majors only. " + GRADE
)
SECOND = (
    "T S 679HA.11 Science: Methods 3 Hours 3 Lecture Hours 0 Lab Hours "
    "Restrictions: Seniors only. " + GRADE + " Academic Level: Upper Division"
)
BODY = TOP + FIRST + " " + SECOND + END


class CatalogTests(unittest.TestCase):
    def test_dotted_topics_missing_level_and_grouped_codes(self):
        a, b = c.parse_ut(URL, BODY)
        self.assertEqual(a["excerpt"], FIRST)
        self.assertIsNone(a["level"])
        self.assertEqual(c.aliases("UT", a["course_code"]), ["TS301A", "TS401A"])
        self.assertEqual(a["pre_corequisites"], "T S 201 and T S 202 or permission.")
        self.assertEqual(a["restrictions"], "Majors only.")
        self.assertEqual(b["course_code"], "T S 679HA.11")
        self.assertEqual(b["title"], "Science: Methods")
        self.assertEqual(b["level"], "Upper Division")
        self.assertIsNone(b["pre_corequisites"])
        self.assertEqual(BODY[b["start"] : b["end"]], SECOND)

    def test_do_not_promote_topic_restrictions_to_parent(self):
        body = BODY.replace(" " + SECOND, " Topic 3: Seminar. Restrictions: Graduates only. " + SECOND)
        self.assertEqual(c.parse_ut(URL, body)[0]["restrictions"], "Majors only.")

    def test_reject_ambiguous_and_unrelated_text(self):
        for body in (
            BODY.replace(END, ""),
            BODY.replace(TOP, ""),
            BODY.replace(SECOND, FIRST),
            BODY.replace(GRADE, ""),
            BODY.replace("T S 679HA.11", "X 320"),
        ):
            self.assertEqual(c.parse_ut(URL, body), [])
        for url in (URL.replace("t_s", "ab"), URL + "?year=old", URL.replace("https:", "http:")):
            self.assertEqual(c.parse_ut(url, BODY), [])


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.src, self.dest = (Path(temp.name) / f for f in ("queue.sqlite", "courses.sqlite"))
        self.conn = sqlite3.connect(self.src)
        self.addCleanup(self.conn.close)
        self.conn.executescript(
            """
            CREATE TABLE documents(id INTEGER PRIMARY KEY,url,captured_at,sha,complete,archive_at);
            CREATE TABLE search(doc_id,body);
        """
        )
        for i, (complete, archive, doc_id) in enumerate(
            [(1, None, 1), (0, None, 2), (1, "2025", 3), (1, None, 999)], 1
        ):
            self.conn.execute(
                "INSERT INTO documents VALUES(?,?,?,?,?,?)",
                (i, URL, "2026-12-01", "a" * 64, complete, archive),
            )
            self.conn.execute("INSERT INTO search(rowid,doc_id,body) VALUES(?,?,?)", (i, doc_id, BODY))
        self.conn.commit()

    def test_materialization_and_integrity(self):
        c.build(self.src, self.dest)
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o600)
        with c.closing(c.reader(self.dest)) as db:
            self.assertEqual(c.verify(self.conn, db), 2)
            self.assertEqual(
                db.execute("SELECT code FROM evidence ORDER BY code").fetchall(),
                [("TS301A",), ("TS401A",), ("TS679HA.11",)],
            )
            self.assertEqual(
                db.execute("SELECT status FROM sources ORDER BY doc_id").fetchall(),
                [("indexed",), ("ineligible",), ("ineligible",), ("missing_text",)],
            )
            self.conn.execute("UPDATE search SET body='changed' WHERE doc_id=1")
            with self.assertRaisesRegex(ValueError, "Source mismatch"):
                c.verify(self.conn, db)

    def test_shifted_fts_rows_do_not_lose_courses(self):
        with self.conn:
            self.conn.execute("UPDATE search SET rowid=77 WHERE doc_id=1")
        c.build(self.src, self.dest)
        with c.closing(c.reader(self.dest)) as db:
            self.assertEqual(c.verify(self.conn, db), 2)
            self.conn.execute("INSERT INTO search VALUES(1,?)", (BODY,))
            with self.assertRaisesRegex(ValueError, "Source mismatch"):
                c.verify(self.conn, db)

    def test_preserve_prior_output(self):
        self.dest.write_bytes(b"prior")
        with self.assertRaises(FileExistsError):
            c.build(self.src, self.dest)
        self.assertEqual(self.dest.read_bytes(), b"prior")

    def test_no_empty_index(self):
        self.conn.execute("UPDATE documents SET complete=0")
        self.conn.commit()
        with self.assertRaises(ValueError):
            c.build(self.src, self.dest)
        self.assertFalse(self.dest.exists())

    def test_reject_edited_lookup(self):
        c.build(self.src, self.dest)
        with c.closing(sqlite3.connect(self.dest)) as db:
            db.execute("UPDATE lookup SET code='WRONG' WHERE code='TS301A'")
            with self.assertRaisesRegex(ValueError, "Evidence mismatch"):
                c.verify(self.conn, db)
