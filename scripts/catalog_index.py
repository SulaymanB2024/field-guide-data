"""Build a separate, local course evidence index from retained collector text."""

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
from tamu_courses import parse as parse_tamu

UT = re.compile(r"https://catalog\.utexas\.edu/courses/([a-z]+(?:_[a-z]+)*)/")
TAMU = re.compile(r"https://catalog\.tamu\.edu/(?:undergraduate|graduate)/course-descriptions/[a-z0-9-]+/")
NUMBER = r"[0-9]{3}[A-Z]{0,2}(?:\.[0-9]+)?"
HOURS = r"[0-9]+(?:[-,][0-9]+)*"
LEVEL = re.compile(
    r"Academic Level: (Upper Division|Lower Division|Doctoral|Professional|Master\'s)(?= |$)"
)
MARKER = "Catalogs › Courses › "
SOURCES = """
SELECT d.id,d.url,d.captured_at,d.sha,d.complete,d.archive_at
FROM documents d
WHERE d.url GLOB 'https://catalog.utexas.edu/courses/*/'
OR d.url GLOB 'https://catalog.tamu.edu/undergraduate/course-descriptions/*/'
OR d.url GLOB 'https://catalog.tamu.edu/graduate/course-descriptions/*/'
ORDER BY d.id
"""


def parse_ut(url, body):
    match = UT.fullmatch(url)
    if not match or body.count(MARKER) != 1:
        return []
    subject = match[1].replace("_", " ").upper()
    first = body.index(MARKER) + len(MARKER)
    if "(" + subject + ")" not in body[first : first + 200]:
        return []
    footer = body.find("Our mission is to create", first)
    if footer < 0:
        return []
    # Require a compact heading with hours. A code mentioned in the prior
    # prerequisites must not consume the grading field and the next title.
    header = re.compile(
        rf"(?<!\w){subject} ({NUMBER}(?:, {NUMBER})*) "
        rf"((?:(?!Grading:|Academic Level:|Repeatable for credit:).){{1,185}}?) ({HOURS} Hours?)\b"
    )
    heads = list(header.finditer(body, first, footer))
    if len(heads) != body.count("Grading:", first, footer):
        return []
    result = []
    seen = set()
    for pos, head in enumerate(heads):
        stop = heads[pos + 1].start() if pos + 1 < len(heads) else footer
        text = body[head.start() : stop].rstrip()
        numbers = head[1].split(", ")
        if (
            text.count("Grading:") != 1
            or text.count("Repeatable for credit:") != 1
            or text.count("Pre/Corequisites:") > 1
            or text.partition("Grading:")[0].count("Restrictions:") > 1
            or text.index("Grading:") >= text.index("Repeatable for credit:")
            or any(num in seen for num in numbers)
        ):
            return []
        seen.update(numbers)
        level = LEVEL.search(text)
        requirements = text.partition("Grading:")[0]
        main, _, limits = requirements.partition("Restrictions:")
        prereq = main.partition("Pre/Corequisites:")[2]
        if "Pre/Corequisites:" in limits:
            return []
        result.append(
            dict(
                course_code=subject + " " + head[1],
                title=head[2],
                credits_text=head[3],
                level=level[1] if level else None,
                start=head.start(),
                end=head.start() + len(text),
                excerpt=text,
                pre_corequisites=prereq.strip() or None,
                restrictions=limits.strip() or None,
            )
        )
    return result


def key(code):
    return "".join(code.upper().split())


def aliases(campus, code):
    if campus == "UT":
        subject, numbers = re.fullmatch(r"([A-Z ]+) ([0-9].*)", code).groups()
        return [key(subject + num) for num in numbers.split(", ")]
    return [key(code)]


SCHEMA = """
CREATE TABLE sources(doc_id INTEGER PRIMARY KEY,campus TEXT,url TEXT,captured_at TEXT,
                     original_sha TEXT,text_sha TEXT,status TEXT);
CREATE TABLE courses(id INTEGER PRIMARY KEY,doc_id INTEGER REFERENCES sources,
                     course_code TEXT,title TEXT,credits_text TEXT,level TEXT,catalog_year TEXT,
                     start INTEGER,end INTEGER,excerpt TEXT,pre_corequisites TEXT,restrictions TEXT,UNIQUE(doc_id,start));
CREATE TABLE lookup(code TEXT,course_id INTEGER REFERENCES courses,PRIMARY KEY(code,course_id));
CREATE VIEW evidence AS SELECT campus,code,course_code,title,credits_text,level,catalog_year,
    pre_corequisites,restrictions,excerpt,url,captured_at,doc_id,start,end,text_sha,original_sha FROM lookup l
    JOIN courses c ON c.id=l.course_id JOIN sources USING(doc_id);
"""


def populate(source, out, *, index=None):
    index = index or IndexedText(source)
    out.executescript(SCHEMA)
    for doc, url, captured, original, complete, archive in source.execute(SOURCES):
        if UT.fullmatch(url):
            campus, parse = "UT", parse_ut
        elif TAMU.fullmatch(url):
            campus, parse = "TAMU", parse_tamu
        else:
            continue
        status, rows, digest = "unmatched", [], None
        if (
            archive is not None
            or complete != 1
            or not captured
            or not re.fullmatch("[a-f0-9]{64}", original or "")
        ):
            status = "ineligible"
        elif not (body := index.read(doc)) or not body.strip():
            status = "missing_text"
        else:
            digest = sha256(body.encode()).hexdigest()
            rows = parse(url, body)
            if rows:
                status = "indexed"
        out.execute(
            "INSERT INTO sources VALUES(?,?,?,?,?,?,?)",
            (doc, campus, url, captured, original, digest, status),
        )
        last = 0
        for r in rows:
            start, end = r["start"], r["end"]
            if not (last <= start < end <= len(body) and r["excerpt"] == body[start:end]):
                raise ValueError(f"Bad evidence span at document {doc}")
            last = end
            cid = out.execute(
                "INSERT INTO courses VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    doc,
                    r["course_code"],
                    r["title"],
                    r["credits_text"],
                    r["level"],
                    r.get("catalog_year"),
                    start,
                    end,
                    r["excerpt"],
                    r.get("pre_corequisites"),
                    r.get("restrictions"),
                ),
            ).lastrowid
            for code in aliases(campus, r["course_code"]):
                out.execute("INSERT INTO lookup VALUES(?,?)", (code, cid))
    out.commit()


def reader(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def verify(source, db, *, index=None):
    index = index or IndexedText(source)
    if (
        db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
        or db.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise ValueError("Invalid course database")
    codes = {}
    for code, cid in db.execute("SELECT code,course_id FROM lookup"):
        codes.setdefault(cid, set()).add(code)
    total = 0
    for doc, url, captured, original, digest, campus in db.execute(
        "SELECT doc_id,url,captured_at,original_sha,text_sha,campus FROM sources WHERE status='indexed'"
    ):
        row = source.execute(
            """SELECT 1 FROM documents d
            WHERE d.id=? AND d.url=? AND d.captured_at=? AND d.sha=? AND d.complete=1 AND d.archive_at IS NULL""",
            (doc, url, captured, original),
        ).fetchone()
        body = index.read(doc) if row else None
        if not body or sha256(body.encode()).hexdigest() != digest:
            raise ValueError(f"Source mismatch at document {doc}")
        expected = (parse_ut if campus == "UT" else parse_tamu)(url, body)
        stored = db.execute(
            """SELECT id,course_code,title,credits_text,level,catalog_year,start,end,
            excerpt,pre_corequisites,restrictions FROM courses WHERE doc_id=? ORDER BY start""",
            (doc,),
        )
        fields = [column[0] for column in stored.description[1:]]
        records = stored.fetchall()
        if not expected or len(expected) != len(records):
            raise ValueError(f"Course count mismatch at document {doc}")
        for (cid, *values), item in zip(records, expected):
            if (
                values != [item.get(k) for k in fields]
                or codes.get(cid) != set(aliases(campus, item["course_code"]))
                or body[item["start"] : item["end"]] != item["excerpt"]
            ):
                raise ValueError(f"Evidence mismatch at document {doc}")
            total += 1
    if not total or total != db.execute("SELECT count(*) FROM courses").fetchone()[0]:
        raise ValueError("Missing or unverified course rows")
    return total


def build(queue, dest):
    # Do not replace any earlier snapshot, even in a concurrent build.
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp) / "catalog.sqlite"
        with closing(reader(queue)) as source, closing(sqlite3.connect(path)) as out:
            source.execute("BEGIN")
            index = IndexedText(source)
            populate(source, out, index=index)
            print("Verified excerpts", verify(source, out, index=index))
            for row in out.execute("SELECT campus,status,count(*) FROM sources GROUP BY 1,2"):
                print(*row)
            for row in out.execute("SELECT campus,count(*),count(DISTINCT code) FROM evidence GROUP BY 1"):
                print("Lookup rows and unique codes", *row)
        path.chmod(0o600)
        os.link(path, dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--queue", type=Path, default=STATE / "queue.sqlite")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--build", action="store_true")
    group.add_argument("--verify", action="store_true")
    group.add_argument("--find", metavar="CODE")
    args = parser.parse_args()
    if args.build:
        build(args.queue, args.database)
    else:
        with closing(reader(args.database)) as db:
            if args.verify:
                with closing(reader(args.queue)) as source:
                    source.execute("BEGIN")
                    print("Verified excerpts", verify(source, db))
            else:
                db.row_factory = sqlite3.Row
                hits = db.execute(
                    "SELECT * FROM evidence WHERE code=? ORDER BY campus,captured_at DESC,doc_id,start",
                    (key(args.find),),
                ).fetchall()
                for hit in hits:
                    print(json.dumps(dict(hit), ensure_ascii=False))
                raise SystemExit(0 if hits else 1)
