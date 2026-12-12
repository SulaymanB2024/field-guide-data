"""Offline measurement of exact reviewed table reuse on distinct source URLs."""

import argparse
from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

import bs4
import scraper_supervisor as engine


def fixture(row_count):
    rows = "".join(f"<tr><td>ACCT {i:03d}</td><td>{i % 8}</td><td>{i % 5}.0</td></tr>"
                   for i in range(row_count))
    return ("<html><body><section><table><tr><th>Course</th><th>Section</th>"
            "<th>Hours</th></tr>" + rows + "</table></section></body></html>").encode()


def measure(pages, rows, supervisor=engine):
    if not 1 <= pages <= 1000 or not 1 <= rows < 20000:
        raise ValueError("Use 1-1000 pages and 1-19999 rows")
    s = supervisor
    raw = fixture(rows)
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch).resolve()
        with patch.object(s, "PROJECT", root), closing(s.connect(root)) as db:
            path = root / "page.gz"
            path.write_bytes(gzip.compress(raw))
            with db:
                db.executemany(
                    """INSERT INTO captures(id,url,sha,captured_at,raw_path,complete,category,state)
                        VALUES(?,?,?,?,?,1,'academics','ready')""",
                    [(i, f"https://example.edu/courses/{i}", s.digest(raw), "2026-01-01T00:00:00Z",
                      str(path)) for i in range(1, pages + 2)]
                )
            first, *others = db.execute("SELECT * FROM captures ORDER BY id")
            s.issue(db, first, "missing_adapter", raw)
            job = s.claim_issue(db, "benchmark")
            table = s.tables(raw)[0]
            s.apply_decision(db, job, {
                "action": "table_adapter", "reason": "Controlled fixture",
                "selector": table["selector"], "expected_headers": table["headers"],
                "url_prefix": first["url"],
            }, "benchmark")
            parses = 0
            parser = bs4.BeautifulSoup.__init__

            def count(*args, **kwargs):
                nonlocal parses
                parses += 1
                return parser(*args, **kwargs)

            with patch.object(bs4.BeautifulSoup, "__init__", count):
                start = time.perf_counter()
                cpu = time.process_time()
                for capture in others:
                    s.extraction(db, capture, s.read_body(capture))
                cpu = time.process_time() - cpu
                elapsed = time.perf_counter() - start
            digest = hashlib.sha256()
            total = 0
            for url, pointer, record in db.execute(
                    "SELECT source_url,source_pointer,record_json FROM source_records ORDER BY 1,2,3"):
                digest.update(s.packed([url, pointer, record]).encode() + b"\n")
                total += 1
            if total != pages * rows or db.execute("SELECT count(*) FROM issues").fetchone()[0] != 1:
                raise ValueError("Incomplete replay or unexpected classifier work")
            return dict(pages=pages, rows=total, parses=parses, seconds=elapsed,
                        cpu_seconds=cpu, records_sha256=digest.hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, default=12)
    parser.add_argument("--rows", type=int, default=80)
    args = parser.parse_args()
    print(json.dumps(measure(args.pages, args.rows), sort_keys=True))
