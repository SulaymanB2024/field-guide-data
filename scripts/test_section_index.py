"""Synthetic public class pages. No network or service effects."""

import sqlite3
import tempfile
from pathlib import Path
import unittest

import section_index as s

URL = s.PREFIX + "20272/12345/"
TITLE = "Class Details - Research Methods (12345) Spring 2027 | Texas Law"
HEADER = "Research Methods Semester: Spring 2027 Course ID: 284W-2 Credit Hours: 2 Unique: 12345"
SECTION = (HEADER + " Registration Status: Waitlisted Course Information Grading Method: "
           "Pass/Fail Allowed (JD only) Registration Information Upperclass-only elective")
BODY = TITLE + " 🔹 Menu " + s.START + SECTION + " Meeting Times Sign in. Final exam Mon."


class ParserTests(unittest.TestCase):
    def test_exact_published_details(self):
        record = s.parse(URL, TITLE, BODY)
        self.assertEqual(record["term_id"], "20272")
        self.assertEqual(record["course_id"], "284W-2")
        self.assertEqual(record["registration_at_capture"], "Waitlisted")
        self.assertEqual(record["grading"], "Pass/Fail Allowed (JD only)")
        self.assertEqual(record["registration_information"], "Upperclass-only elective")
        self.assertEqual(record["excerpt"], SECTION)
        self.assertEqual(BODY[record["start"]:record["end"]], SECTION)

    def test_paired_sections_do_not_switch_identities(self):
        for tail, key in [
            ("Unique: 12345 Online-only Class Unique: 12346", "online_section_id"),
            ("Alternate Class Unique: 12346 Mark as a favorite Class Unique: 12345 Mark as a favorite",
             "alternate_section_id"),
        ]:
            body = BODY.replace("Unique: 12345", tail)
            r = s.parse(URL, TITLE, body)
            self.assertEqual(r["section_id"], "12345")
            self.assertEqual(r[key], "12346")
            self.assertIsNone(s.parse(URL, TITLE, body.replace("12346", "12345")))
            self.assertIsNone(s.parse(URL, TITLE, body.replace("Unique: 12345", "Unique: 12340")))

    def test_absent_fields_remain_unknown(self):
        body = BODY.replace(SECTION, HEADER + " Course Information Registration Information")
        r = s.parse(URL, TITLE, body)
        for k in ("grading", "registration_information", "registration_at_capture",
                  "online_section_id", "alternate_section_id"):
            self.assertIsNone(r[k])

    def test_strict_identity_and_section_boundaries(self):
        for changed in (URL.replace("20272", "20279"), URL.replace("20272", "20262"),
                        URL.replace("12345", "12346"), URL + "?v=1", URL.replace("https:", "http:"),
                        URL.replace(".edu/", ".edu.example/")):
            self.assertIsNone(s.parse(changed, TITLE, BODY))
        for changed in (BODY.replace(" Semester: Spring", " Semester: Summer"),
                        BODY.replace("Unique: 12345", "Unique: 23456"), BODY.replace("Meeting Times", ""),
                        BODY.replace("Pass/Fail Allowed (JD only)", "Unknown"),
                        BODY.replace("Waitlisted", "TBD"), BODY + s.START, BODY.replace(TITLE, "Other"),
                        BODY.replace("Research Methods Semester:", "Another course Semester:")):
            self.assertIsNone(s.parse(URL, TITLE, changed))
        self.assertIsNone(s.parse(URL, TITLE + " extra", BODY))


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.src = Path(folder.name) / "queue.sqlite"
        self.dest = Path(folder.name) / "sections.sqlite"
        self.q = sqlite3.connect(self.src)
        self.addCleanup(self.q.close)
        self.q.executescript("""
            CREATE TABLE documents(id INTEGER PRIMARY KEY,url,captured_at,archive_at,sha,complete,title);
            CREATE VIRTUAL TABLE search USING fts5(doc_id UNINDEXED,title,body);
        """)
        for i, (archive, complete, body) in enumerate([
            (None, 1, BODY), (None, 0, BODY), ("2025", 1, BODY), (None, 1, None),
            (None, 1, "unrecognized"), (None, 1, BODY.replace("Waitlisted", "Closed")),
        ], 1):
            self.q.execute("INSERT INTO documents VALUES(?,?,?,?,?,?,?)",
                           (i, URL, f"2026-11-{i:02}T00:00:00Z", archive, "a" * 64, complete, TITLE))
            if body:
                self.q.execute("INSERT INTO search(rowid,doc_id,title,body) VALUES(?,?,?,?)",
                               (i + 22, i, TITLE, body))
        self.q.commit()

    def test_full_replay_keeps_capture_history_and_tracks_exclusions(self):
        self.assertEqual(s.build(self.src, self.dest), 2)
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o600)
        with s.closing(s.reader(self.dest)) as db:
            self.assertEqual(s.verify(self.q, db), 2)
            self.assertEqual(dict(db.execute("SELECT status,count(*) FROM sources GROUP BY status")),
                             dict(indexed=2, ineligible=2, missing_text=1, unmatched=1))
            db.row_factory = sqlite3.Row
            self.assertEqual([x["registration_at_capture"] for x in s.find(db, "284w-2", "20272", "12345")],
                             ["Closed", "Waitlisted"])
            self.assertEqual(list(s.find(db, "284W")), [])
            self.assertEqual(list(s.find(db, "284w-2", "20269")), [])
            with self.assertRaisesRegex(ValueError, "--term"):
                s.find(db, "284W-2", section="12345")
        with self.assertRaises(FileExistsError):
            s.build(self.src, self.dest)

    def test_reject_tampered_rows_or_missing_exclusions(self):
        s.build(self.src, self.dest)
        with s.closing(sqlite3.connect(self.dest)) as db:
            for query in ("DELETE FROM sections WHERE doc_id=1", "DELETE FROM sources WHERE doc_id=2",
                          "UPDATE sections SET grading='Other'", "UPDATE sources SET url='x'",
                          "UPDATE sections SET excerpt='altered'"):
                db.execute(query)
                with self.assertRaises(ValueError):
                    s.verify(self.q, db)
                db.rollback()
            self.q.execute("UPDATE search SET body='changed' WHERE doc_id=1")
            with self.assertRaises(ValueError):
                s.verify(self.q, db)

    def test_empty_input_never_publishes(self):
        with self.q:
            self.q.execute("UPDATE documents SET complete=0")
        with self.assertRaises(ValueError):
            s.build(self.src, self.dest)
        self.assertFalse(self.dest.exists())
