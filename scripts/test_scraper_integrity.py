"""Check aggregate reporting and rejection of inconsistent staging."""

import sqlite3
import tempfile
from pathlib import Path
import unittest

import scraper_integrity as audit
import scraper_supervisor as s


class AuditTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "pipeline.sqlite"
        self.d = s.connect(self.path.parent)
        self.addCleanup(self.d.close)
        with self.d:
            self.d.execute("INSERT INTO extractions VALUES('k','site','digest','parser','v1',1,'now')")
            self.d.execute("INSERT INTO records VALUES('r','k','plan','/0',?)",
                           (s.packed(dict(record_type="plan", source_pointer="/0")),))
            self.d.executemany("""INSERT INTO captures(id,url,sha,complete,state,extraction_key)
                VALUES(?,'site','digest',1,'extracted','k')""", [(1,), (2,)])
            self.d.execute("INSERT INTO refresh_sources VALUES('site',2,0,24,'waiting')")

    def test_counts_observations_separately(self):
        result = audit.audit(self.path)
        self.assertTrue(result["ok"])
        self.assertEqual(result["records"], 1)
        self.assertEqual(result["observations"], 2)
        self.assertEqual(result["records_by_adapter"], {"parser": 1})
        self.assertEqual(result["refresh_contracts"], 1)

    def test_corruption_checks_are_specific_and_read_only(self):
        for sql, check in (
            ("UPDATE captures SET archive_at='2020' WHERE id=2", "invalid_refresh_targets"),
            ("UPDATE captures SET complete=0", "bad_capture_links"),
            ("UPDATE captures SET sha='drifted'", "bad_capture_links"),
            ("UPDATE captures SET extraction_key=NULL", "detached_extractions"),
            ("UPDATE records SET record_json='malformed'", "bad_record_metadata"),
            ("UPDATE records SET source_pointer='/wrong'", "bad_record_metadata"),
            ("UPDATE records SET extraction_key='missing'", "orphan_records"),
            ("UPDATE extractions SET records=3", "wrong_output_counts"),
        ):
            with self.subTest(check=check):
                copy = Path(self.path.parent) / (check + ".sqlite")
                db = sqlite3.connect(copy)
                try:
                    self.d.backup(db)
                    with db:
                        db.execute(sql)
                    before = db.execute("PRAGMA data_version").fetchone()
                    result = audit.audit(copy)
                    self.assertFalse(result["ok"])
                    self.assertGreater(result["checks"][check], 0)
                    self.assertEqual(db.execute("PRAGMA data_version").fetchone(), before)
                finally:
                    db.close()

    def test_approved_deferrals_only(self):
        with self.d:
            self.d.execute("INSERT INTO captures(id,state,issue_id) VALUES(3,'needs_adapter','group')")
            self.d.execute("INSERT INTO issues(id,state,kind,decision) VALUES('group','deferred','missing_adapter','{}')")
        self.assertTrue(audit.audit(self.path)["ok"])
        with self.d:
            self.d.execute("UPDATE issues SET decision=?", (s.packed(dict(action="defer")),))
        self.assertEqual(audit.audit(self.path)["checks"]["stale_deferrals"], 1)

    def test_missing_and_empty_input_do_not_pass(self):
        missing = self.path.parent / "missing.sqlite"
        with self.assertRaises(sqlite3.OperationalError):
            audit.audit(missing)
        self.assertFalse(missing.exists())
        empty = self.path.parent / "empty"
        s.connect(empty).close()
        self.assertFalse(audit.audit(empty / "pipeline.sqlite")["ok"])
