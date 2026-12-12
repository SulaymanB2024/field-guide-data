"""Index published UT Law class sections from saved public text, offline."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from scraper_index import IndexedText
from scraper_service import STATE

PREFIX = "https://law.utexas.edu/courses/class-details/"
URL = re.compile(re.escape(PREFIX) + r"([0-9]{4})([269])/([0-9]{5})/")
SEASONS = {"2": "Spring", "6": "Summer", "9": "Fall"}
START = "Breadcrumb navigation Texas Law Home Course Schedule "
HEADER = re.compile(
    r"(?P<title>[^\n]{1,250}?) Semester: (?P<semester>(?:Spring|Summer|Fall) [0-9]{4}) "
    r"Course ID: (?P<course_id>[A-Z]?[0-9]{3}[A-Z]{0,2}(?:-[0-9]{1,2})?) "
    r"Credit Hours: (?P<credits>[0-9]{1,2}) "
    r"(?:Unique: (?P<section>[0-9]{5})(?: Online-only Class Unique: (?P<online>[0-9]{5}))?"
    r"|Alternate Class Unique: (?P<alternate>[0-9]{5}) Mark as a favorite "
    r"Class Unique: (?P<primary>[0-9]{5}) Mark as a favorite)"
    r"(?: Registration Status: (?P<registration_at_capture>Open|Closed|Waitlisted|Full))?"
)
GRADING = re.compile(r"Grading Method: (Pass/Fail (?:Not Allowed|Allowed \(JD only\)|Mandatory))(?= |$)")
FIELDS = (
    "term_id", "semester", "section_id", "course_id", "title", "credits", "grading",
    "registration_information", "registration_at_capture", "online_section_id",
    "alternate_section_id", "start", "end", "excerpt",
)


def parse(url, title, body):
    """Return one section only if URL, published heading and body agree."""
    identity = URL.fullmatch(url)
    if not identity or body.count(START) != 1:
        return None
    year, digit, unique = identity.groups()
    start = body.index(START) + len(START)
    end = body.find(" Meeting Times", start)
    if end < 0 or end - start > 2400:
        return None
    excerpt = body[start:end]
    if excerpt.count(" Course Information ") != 1 or excerpt.count(" Registration Information") != 1:
        return None
    head, rest = excerpt.split(" Course Information ")
    m = HEADER.fullmatch(head)
    if not m or (m["section"] or m["primary"]) != unique or unique in (m["online"], m["alternate"]):
        return None
    semester = SEASONS[digit] + " " + year
    if m["semester"] != semester or title != f'Class Details - {m["title"]} ({unique}) {semester} | Texas Law':
        return None
    if not body.startswith(title + " "):
        return None
    details, _, registration = rest.partition("Registration Information")
    if registration and not registration.startswith(" "):
        return None
    grading = GRADING.search(details)
    if details.count("Grading Method:") != int(bool(grading)):
        return None
    return dict(
        term_id=year + digit, semester=semester, section_id=unique, course_id=m["course_id"],
        title=m["title"], credits=m["credits"], grading=grading[1] if grading else None,
        registration_information=registration.strip() or None,
        registration_at_capture=m["registration_at_capture"], online_section_id=m["online"],
        alternate_section_id=m["alternate"], start=start, end=end, excerpt=excerpt,
    )


SCHEMA = """
CREATE TABLE snapshot(last_document INTEGER NOT NULL);
CREATE TABLE sources(doc_id INTEGER PRIMARY KEY, url TEXT, captured_at TEXT, archive_at TEXT,
 original_sha TEXT, text_sha TEXT, status TEXT NOT NULL);
CREATE TABLE sections(doc_id INTEGER PRIMARY KEY REFERENCES sources,
 term_id TEXT, semester TEXT, section_id TEXT, course_id TEXT, title TEXT, credits TEXT,
 grading TEXT, registration_information TEXT, registration_at_capture TEXT,
 online_section_id TEXT, alternate_section_id TEXT, start INTEGER, end INTEGER, excerpt TEXT);
CREATE INDEX course_sections ON sections(course_id,term_id,section_id);
CREATE INDEX term_section ON sections(term_id,section_id);
CREATE VIEW evidence AS SELECT * FROM sections JOIN sources USING(doc_id);
"""


def observations(source, last, index):
    for doc, url, captured, archive, sha, complete, title in source.execute(
        """SELECT id,url,captured_at,archive_at,sha,complete,title FROM documents
           WHERE url GLOB ? AND id<=? ORDER BY id""", (PREFIX + "*", last)
    ):
        status, digest, record = "ineligible", None, None
        if (URL.fullmatch(url) and complete == 1 and archive is None and captured
                and re.fullmatch("[a-f0-9]{64}", sha or "")):
            body = index.read(doc, max_bytes=4 * 1024 * 1024)
            if not body:
                status = "missing_text"
            else:
                digest = sha256(body.encode()).hexdigest()
                record = parse(url, title, body)
                status = "indexed" if record else "unmatched"
        yield (doc, url, captured, archive, sha, digest, status), (
            (doc, *(record[k] for k in FIELDS)) if record else None
        )


def populate(source, db, index):
    db.executescript(SCHEMA)
    last = source.execute("SELECT coalesce(max(id),0) FROM documents").fetchone()[0]
    db.execute("INSERT INTO snapshot VALUES(?)", (last,))
    for src, record in observations(source, last, index):
        db.execute("INSERT INTO sources VALUES(?,?,?,?,?,?,?)", src)
        if record:
            db.execute("INSERT INTO sections VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", record)
    db.commit()


def verify(source, db, index=None):
    if (db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
            or db.execute("PRAGMA foreign_key_check").fetchone()):
        raise ValueError("Invalid section database")
    (last,), = db.execute("SELECT last_document FROM snapshot")
    if type(last) is not int or last < 1:
        raise ValueError("Invalid snapshot boundary")
    sources = iter(db.execute("SELECT * FROM sources ORDER BY doc_id"))
    records = iter(db.execute("SELECT * FROM sections ORDER BY doc_id"))
    count = 0
    for src, record in observations(source, last, index or IndexedText(source)):
        if src != next(sources, None) or (record and record != next(records, None)):
            raise ValueError(f"Section evidence mismatch at document {src[0]}")
        count += int(record is not None)
    if not count or next(sources, None) or next(records, None):
        raise ValueError("Missing or extra section evidence")
    return count


def reader(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)


def build(queue, dest):
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp) / "sections.sqlite"
        with closing(reader(queue)) as source, closing(sqlite3.connect(path)) as db:
            source.execute("BEGIN")
            index = IndexedText(source)
            populate(source, db, index)
            count = verify(source, db, index)
        path.chmod(0o600)
        os.link(path, dest)
    return count


def find(db, course, term=None, section=None):
    if section and not term:
        raise ValueError("Section numbers repeat across terms. Supply --term too.")
    return db.execute(
        """SELECT * FROM evidence WHERE course_id=? AND (? IS NULL OR term_id=?)
           AND (? IS NULL OR section_id=?) ORDER BY term_id DESC,section_id,captured_at DESC,doc_id""",
        (course.strip().upper(), term, term, section, section),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--queue", type=Path, default=STATE / "queue.sqlite")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--build", action="store_true")
    group.add_argument("--verify", action="store_true")
    group.add_argument("--find", metavar="COURSE_ID")
    parser.add_argument("--term")
    parser.add_argument("--section")
    args = parser.parse_args()
    if (args.term or args.section) and not args.find or args.section and not args.term:
        parser.error("--section requires --term and --find. --term requires --find.")
    if args.build:
        print("Verified sections", build(args.queue, args.database))
    elif args.verify:
        with closing(reader(args.database)) as db, closing(reader(args.queue)) as source:
            source.execute("BEGIN")
            print("Verified sections", verify(source, db))
    else:
        with closing(reader(args.database)) as db:
            db.row_factory = sqlite3.Row
            found = False
            for row in find(db, args.find, args.term, args.section):
                print(json.dumps(dict(row), ensure_ascii=False))
                found = True
            raise SystemExit(0 if found else 1)
