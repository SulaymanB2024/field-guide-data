"""Read retained text by its explicit document link, never by coincident IDs."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3


class IndexedText:
    """One lookup map per read snapshot. No source DB writes or body cache.

    FTS5 doc_id is an UNINDEXED column. Scan those links once instead of
    scanning every text body for each requested document. A repair, gap or
    deletion can shift FTS rowid independently of documents.id.
    """

    def __init__(self, source):
        self.source = source
        self._links = None
        self._counts = None
        # Older export fixtures lack titles. Where available, require both
        # independent copies to agree before trusting a recovered text link.
        self._title_check = "d.title IS f.title" if all(
            any(r[1] == "title" for r in source.execute(f"PRAGMA table_info({table})"))
            for table in ("documents", "search")
        ) else "1"

    def _scan(self):
        if self._links is not None:
            return
        links = {}
        ambiguous = set()
        mismatches = set()
        invalid = orphans = rows = 0
        for rowid, doc, actual, titles_match in self.source.execute(
            f"""SELECT f.rowid, f.doc_id, d.id, {self._title_check}
                FROM search f LEFT JOIN documents d ON d.id=f.doc_id"""
        ):
            rows += 1
            if type(doc) is not int or doc <= 0:
                invalid += 1
            elif actual is None:
                orphans += 1
            elif doc in links or doc in mismatches or doc in ambiguous:
                links.pop(doc, None)
                mismatches.discard(doc)
                ambiguous.add(doc)
            elif not titles_match:
                mismatches.add(doc)
            else:
                links[doc] = rowid
        documents = self.source.execute("SELECT count(*) FROM documents").fetchone()[0]
        self._counts = {
            "documents": documents, "search_rows": rows, "matched": len(links),
            "shifted": sum(doc != rowid for doc, rowid in links.items()),
            "missing": documents - len(links) - len(ambiguous) - len(mismatches),
            "duplicate_document_ids": len(ambiguous), "title_mismatches": len(mismatches),
            "orphan_rows": orphans, "invalid_id_rows": invalid,
        }
        self._links = links

    def audit(self):
        self._scan()
        return self._counts.copy()

    def read(self, doc, *, max_bytes=None):
        """Return the single linked text or None. The caller checks source scope."""
        self._scan()
        rowid = self._links.get(doc)
        if rowid is None:
            return None
        row = self.source.execute(
            f"""SELECT f.body FROM search f JOIN documents d ON d.id=f.doc_id
                WHERE f.rowid=? AND f.doc_id=? AND {self._title_check}
                AND (? IS NULL OR length(CAST(f.body AS BLOB))<=?)""",
            (rowid, doc, max_bytes, max_bytes),
        ).fetchone()
        return row[0] if row and isinstance(row[0], str) else None


def audit(queue):
    with closing(sqlite3.connect(queue.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        source.execute("BEGIN")
        return IndexedText(source).audit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("queue", type=Path)
    print(json.dumps(audit(parser.parse_args().queue), sort_keys=True))
