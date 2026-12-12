"""Replay retained UCF program summaries and published rate pairs offline."""

import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from scraper_index import IndexedText
from scraper_service import STATE

PREFIX = "https://www.ucf.edu/degree/"
PAGE = re.compile(re.escape(PREFIX) + r"[a-z0-9-]+/(?:[a-z0-9-]+/)?")
MARKER = "Program at a Glance Program "
INTRO = re.compile(
    r"(Bachelor|Master|Doctorate|Minor|Undergraduate Certificate|Graduate Certificate|"
    r"Specialist|Professional Program) College\(s\) (.{1,250}?) Department\(s\) "
)
MONEY = r"\$[0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]{2})?"
RATES = re.compile(
    rf"(.{{1,120}}?) In State Tuition Out of State Tuition ({MONEY}) per (credit hour|year) "
    rf"({MONEY}) per \3(?= Learn more about the cost to attend UCF\.)"
)


def parse(url, title, body):
    if (not PAGE.fullmatch(url) or not title or not body.startswith(title + " ")
            or body.count(MARKER) != 1):
        return None
    start = body.index(MARKER)
    intro = INTRO.match(body, start + len(MARKER))
    if not intro:
        return None
    # The text index flattens table columns. Keep the pair in published order
    # without assigning either amount to an individual residency classification.
    match = RATES.match(body, intro.end())
    end = match.end() if match else intro.end() - len(" Department(s) ")
    return dict(
        program_type=intro[1], college=intro[2], department=match[1] if match else None,
        published_amounts=[match[2], match[4]] if match else None,
        per=match[3] if match else None, start=start, end=end, excerpt=body[start:end],
    )


def observations(db, highwater):
    index = IndexedText(db)
    for doc, url, title, captured, archive, sha, complete in db.execute(
        """SELECT id,url,title,captured_at,archive_at,sha,complete FROM documents
           WHERE url GLOB ? AND id<=? ORDER BY id""", (PREFIX + "*", highwater)
    ):
        row = dict(doc_id=doc, url=url, title=title, captured_at=captured, archive_at=archive,
                   source_sha=sha, text_sha=None, status="ineligible", program=None)
        if (PAGE.fullmatch(url) and complete == 1 and archive is None and captured
                and re.fullmatch("[a-f0-9]{64}", sha or "")):
            body = index.read(doc, max_bytes=4 * 1024 * 1024)
            if body:
                row["text_sha"] = hashlib.sha256(body.encode()).hexdigest()
                row["program"] = parse(url, title, body)
                row["status"] = "indexed" if row["program"] else "unmatched"
            else:
                row["status"] = "missing_text"
        yield row


def replay(queue, dest, *, verify=False):
    counts = Counter()
    with closing(sqlite3.connect(queue.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        last = db.execute("SELECT coalesce(max(id),0) FROM documents").fetchone()[0]
        if verify:
            saved = json.loads(dest.read_text(encoding="utf-8"))
            boundary = saved["last_document"]
            if type(boundary) is not int or not 0 < boundary <= last:
                raise ValueError("Bad document boundary")
            last = boundary
        sources = list(observations(db, last))
    for row in sources:
        counts[row["status"]] += 1
        if row["program"]:
            counts[row["program"]["per"] or "no_rate_pair"] += 1
    if not counts["indexed"]:
        raise ValueError("No verified programs")
    data = dict(last_document=last, counts=dict(counts), sources=sources)
    if verify:
        if data != saved:
            raise ValueError("Program snapshot differs from source replay")
    else:
        with tempfile.TemporaryDirectory(dir=dest.parent) as directory:
            scratch = Path(directory) / "programs.json"
            scratch.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            scratch.chmod(0o600)
            os.link(scratch, dest)
    return dict(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--queue", type=Path, default=STATE / "queue.sqlite")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    print(json.dumps(replay(args.queue, args.snapshot, verify=args.verify), sort_keys=True))
