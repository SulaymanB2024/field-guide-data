"""Retained document linkage must survive independent SQLite row sequences."""

import sqlite3
import unittest

from scraper_index import IndexedText


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE documents(id INTEGER PRIMARY KEY,title TEXT);
            CREATE VIRTUAL TABLE search USING fts5(doc_id UNINDEXED,title,body);
            INSERT INTO documents VALUES(1,'One'),(2,'Two'),(3,'Three'),(4,'Four'),(5,'Five');
            INSERT INTO search(rowid,doc_id,title,body) VALUES
                (1,1,'One','ok'),(2,3,'Three','✓'),(9,2,'Two','other'),
                (8,4,'Different','bad title'),(10,999,'Orphan','no document'),
                (11,'5','Five','type mismatch');
        """)

    def test_shifted_ids_and_counts(self):
        index = IndexedText(self.db)
        self.assertEqual([index.read(i) for i in range(1, 6)], ['ok', 'other', '✓', None, None])
        self.assertEqual(index.audit(), dict(documents=5, search_rows=6, matched=3,
                                             shifted=2, missing=1, duplicate_document_ids=0,
                                             title_mismatches=1, orphan_rows=1, invalid_id_rows=1))
        self.assertIsNone(index.read(3, max_bytes=2))
        self.assertEqual(index.read(3, max_bytes=3), '✓')

    def test_duplicate_rejects_all_rows_including_coincident_id(self):
        self.db.execute("INSERT INTO search VALUES(1,'One','second copy')")
        self.db.execute("INSERT INTO search VALUES(4,'Four','exact copy')")
        self.db.execute("INSERT INTO search VALUES(4,'Four','third copy')")
        index = IndexedText(self.db)
        self.assertIsNone(index.read(1))
        self.assertIsNone(index.read(4))
        self.assertEqual(index.audit()['duplicate_document_ids'], 2)
        self.assertEqual(index.audit()['title_mismatches'], 0)

    def test_recheck_link_and_title_at_read_time(self):
        index = IndexedText(self.db)
        self.assertEqual(index.read(1), 'ok')
        self.db.execute("UPDATE search SET doc_id=42 WHERE rowid=1")
        self.db.execute("UPDATE documents SET title='Updated' WHERE id=2")
        self.assertIsNone(index.read(1))
        self.assertIsNone(index.read(2))

    def test_no_rescan_per_source(self):
        statements = []
        self.db.set_trace_callback(statements.append)
        index = IndexedText(self.db)
        for doc in range(1, 6):
            index.read(doc)
        self.assertEqual(sum("FROM search f LEFT JOIN documents" in s for s in statements), 1)
