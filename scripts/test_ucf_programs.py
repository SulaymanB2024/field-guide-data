"""UCF summary extraction on synthetic retained documents."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import ucf_programs as u

URL = u.PREFIX + "sample-bs/track/"
TITLE = "Sample Degree | UCF"
GLANCE = u.MARKER + "Bachelor College(s) College of Sciences"
COST = " Department(s) Biology In State Tuition Out of State Tuition $212.28 per credit hour $1,276.48 per credit hour"
BODY = TITLE + " ✪ " + GLANCE + COST + " Learn more about the cost to attend UCF. Deadlines"


class ProgramTests(unittest.TestCase):
    def test_published_order_and_unit(self):
        r = u.parse(URL, TITLE, BODY)
        self.assertEqual(r["published_amounts"], ["$212.28", "$1,276.48"])
        self.assertEqual(r["per"], "credit hour")
        self.assertEqual(r["excerpt"], BODY[r["start"]:r["end"]])
        self.assertEqual(r["department"], "Biology")
        self.assertEqual(u.parse(URL, TITLE, BODY.replace("credit hour", "year"))["per"], "year")

    def test_missing_or_ambiguous_rates_remain_unknown(self):
        for body in (BODY.replace(COST, " Department(s) Biology Other content"),
                     BODY.replace("credit hour", "year", 1), BODY.replace("212.28", "200x"),
                     BODY.replace("Learn more", "More")):
            program = u.parse(URL, TITLE, body)
            self.assertIsNone(program["published_amounts"])
            self.assertIsNone(program["department"])
            self.assertEqual(program["excerpt"], GLANCE)

    def test_reject_ambiguous_heading_and_modal(self):
        self.assertIsNone(u.parse(URL, TITLE, BODY + GLANCE))
        self.assertIsNone(u.parse(URL, "Other title", BODY))
        self.assertIsNone(u.parse(URL + "?modal=y", TITLE, BODY))
        self.assertIsNone(u.parse(URL.replace(".edu/", ".edu.example/"), TITLE, BODY))

    def test_safely_replay_shifted_rows_and_exclusions(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dest = Path(tmp) / "queue.sqlite", Path(tmp) / "degrees.json"
            db = sqlite3.connect(src)
            self.addCleanup(db.close)
            db.executescript("""
                CREATE TABLE documents(id INTEGER PRIMARY KEY,url,title,captured_at,archive_at,sha,complete);
                CREATE VIRTUAL TABLE search USING fts5(doc_id UNINDEXED,title,body);
            """)
            with db:
                for i, (url, complete, archive, body) in enumerate([
                    (URL, 1, None, BODY), (URL, 0, None, BODY), (URL, 1, "2022", BODY),
                    (URL, 1, None, None), (URL, 1, None, "Other"), (URL+"?modal=y", 1, None, BODY),
                ], 1):
                    db.execute("INSERT INTO documents VALUES(?,?,?,?,?,?,?)",
                               (i, url, TITLE, "2026-12-01", archive, "a"*64, complete))
                    if body:
                        db.execute("INSERT INTO search(rowid,doc_id,title,body) VALUES(?,?,?,?)",
                                   (i+5, i, TITLE, body))
            expected = {"indexed": 1, "credit hour": 1, "ineligible": 3, "unmatched": 1, "missing_text": 1}
            self.assertEqual(u.replay(src, dest), expected)
            self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
            self.assertEqual(u.replay(src, dest, verify=True), expected)
            with self.assertRaises(FileExistsError):
                u.replay(src, dest)
            edited = json.loads(dest.read_text())
            edited["sources"][0]["program"]["published_amounts"][0] = "$0"
            dest.write_text(json.dumps(edited))
            with self.assertRaisesRegex(ValueError, "differs"):
                u.replay(src, dest, verify=True)
