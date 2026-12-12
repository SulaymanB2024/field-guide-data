from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import retained_listings as importer
import scraper_supervisor as supervisor

URL = "https://700river.com/floorplans/unit-" + "a"*32 + "/"
STAMP = "2026-11-29T11:50:00Z"
HTML = (b"<html><body>#111 | Lease <article>#111 1 bed 1 bath 622 sq. ft. Floorplan A1 "
        b"Floor 1 Available Now $1,155 /mo* 12 months $1,050 Base Rent</article></body></html>")


class RetainedListings(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        sha = hashlib.sha256(HTML).hexdigest()
        self.payload = dict(sha256=sha, bytes=len(HTML), url=URL, final_url=URL, captured_at=STAMP, how="direct")
        self.row = dict(id=importer.source_id(URL, STAMP, sha), url=URL, sha256=sha, captured_at=STAMP,
                        raw_path=f"raw/{sha[:2]}/{sha}.html.gz", archive_at=None, origin="new_capture",
                        payload=json.dumps(self.payload))
        self.path = self.root / self.row["raw_path"]
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(gzip.compress(HTML))

    def test_verifies_gzip_and_receipt(self):
        self.assertEqual(importer.read_source(self.root, self.row), (self.path, HTML))
        for patch_row in (dict(raw_path="../capture.gz"), dict(archive_at="1999"),
                          dict(origin="contact_form_excluded"), dict(id="bad")):
            with self.assertRaises(ValueError):
                importer.read_source(self.root, self.row | patch_row)
        self.path.write_bytes(gzip.compress(HTML.replace(b"1,155", b"2,155")))
        with self.assertRaises(ValueError):
            importer.read_source(self.root, self.row)

    def test_destination_and_source_digests_must_agree(self):
        for patch_meta in (dict(final_url=URL+"apply"), dict(bytes=len(HTML)+1),
                           dict(captured_at=""), dict(http_status=403), dict(sha256="0"*64),
                           dict(how="unknown"), dict(partial=True), dict(complete=False)):
            with self.assertRaises(ValueError):
                importer.read_source(self.root, self.row | dict(payload=json.dumps(self.payload | patch_meta)))

    def test_historical_registration_never_schedules_or_reassigns_a_current_job(self):
        with closing(sqlite3.connect(self.root / "state.sqlite")) as db:
            db.execute("CREATE TABLE sources(id,url,sha256,captured_at,raw_path,archive_at,origin,payload)")
            db.execute("INSERT INTO sources VALUES(:id,:url,:sha256,:captured_at,:raw_path,:archive_at,:origin,:payload)",
                       self.row)
            db.commit()
        with closing(sqlite3.connect(self.root / "queue.sqlite")) as db:
            db.execute("CREATE TABLE documents(id INTEGER PRIMARY KEY,url,sha,captured_at,archive_at,origin,raw_path,complete)")
            db.execute("CREATE TABLE jobs(url,quality_category,meta,state)")
            db.execute("""INSERT INTO jobs VALUES(?,'offers','{"property_id":"do-not-inherit"}','hold')""", (URL,))
            db.commit()

        def insert(db, url, raw, path, stamp, *, origin, complete):
            db.execute("INSERT INTO documents VALUES(NULL,?,?,?,NULL,?,?,?)",
                       (url, hashlib.sha256(raw).hexdigest(), stamp, origin, str(path), complete))
            db.commit()

        self.assertEqual(importer.register(self.root, self.root)["counts"]["pending"], 1)
        self.assertEqual(importer.register(self.root, self.root, insert)["counts"]["registered"], 1)
        self.assertEqual(importer.register(self.root, self.root, insert)["counts"]["already_registered"], 1)
        with patch.object(supervisor, "PROJECT", self.root), closing(supervisor.connect(self.root)) as db:
            self.assertEqual(supervisor.sync(db, self.root), 1)
            self.assertEqual(supervisor.extract_pending(db), 1)
            src = db.execute("SELECT * FROM source_records").fetchone()
            self.assertEqual(src["source_sha256"], self.row["sha256"])
            self.assertEqual(src["captured_at"], STAMP)
            self.assertEqual(src["category"], "historical")
            meta = json.loads(src["meta"])
            self.assertNotIn("property_id", meta)
            self.assertEqual(meta["source_id"], self.row["id"])
            self.assertEqual(db.execute("SELECT count(*) FROM refresh_sources").fetchone()[0], 0)
        with closing(sqlite3.connect(self.root / "queue.sqlite")) as db:
            self.assertEqual(db.execute("SELECT state FROM jobs").fetchone(), ("hold",))
