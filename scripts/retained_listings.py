"""Register verified historical listing HTML with the existing private collector.

Inputs are the closed UT source registry and immutable source bodies. No discovery,
job changes, HTTP requests or automatic refresh of these imported observations.
"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
import gzip
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys

from listing_evidence import MAX_BYTES, endpoint, extract_raw
from scraper_service import BASE, PROJECT, STATE

ORIGIN = "retained_public_listing_v1"
ACQUISITION = PROJECT / "utaustin/acquisition"


def source_id(url, captured_at, sha):
    value = json.dumps([url, captured_at, sha, None], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(value.encode()).hexdigest()


def read_source(root, row):
    """Verify the exact registry binding. A joined path or digest alone is insufficient."""
    url, stamp, sha = row["url"], row["captured_at"], row["sha256"]
    if (not endpoint(url) or row["archive_at"] is not None
            or row["origin"] not in ("existing_capture", "new_capture")
            or not re.fullmatch("[a-f0-9]{64}", sha or "")
            or not stamp or datetime.fromisoformat(stamp).utcoffset() is None
            or row["id"] != source_id(url, stamp, sha)):
        raise ValueError("registry_identity")
    meta = json.loads(row["payload"])
    if not isinstance(meta, dict) or meta.get("url") != url or meta.get("final_url") != url:
        raise ValueError("different_or_unknown_destination")
    if (meta.get("how") != "direct" or meta.get("sha256") != sha or meta.get("captured_at") != stamp
            or "declared_sha256" in meta or meta.get("archive_at") or meta.get("archived_at")
            or type(meta.get("bytes")) is not int or not 0 < meta["bytes"] <= MAX_BYTES
            or meta.get("complete", True) is not True or meta.get("partial")
            or meta.get("http_status", 200) != 200):
        raise ValueError("missing_or_conflicting_receipt")
    relative = f"raw/{sha[:2]}/{sha}.html.gz"
    path = root.resolve() / relative
    if row["raw_path"] != relative or path.resolve() != path or path.stat().st_size > MAX_BYTES:
        raise ValueError("unverified_path")
    with gzip.open(path, "rb") as handle:
        raw = handle.read(MAX_BYTES + 1)
    if hashlib.sha256(raw).hexdigest() != sha or len(raw) != meta["bytes"]:
        raise ValueError("source_changed")
    if not re.search(br"</html>\s*\Z", raw[-1024:], re.I):
        raise ValueError("missing_document_end")
    return path, raw


def register(root, target, index_body=None):
    """The established single-source indexer handles the FTS link and document ID."""
    stats, exclusions, kinds = Counter(), Counter(), Counter()
    hosts = set()
    urls = set()
    mode = "rw" if index_body else "ro"
    with closing(sqlite3.connect((root / "state.sqlite").as_uri()+"?mode=ro", uri=True)) as source, \
         closing(sqlite3.connect((target / "queue.sqlite").as_uri()+"?mode="+mode,
                                 uri=True, timeout=10)) as queue:
        source.row_factory = sqlite3.Row
        source.execute("BEGIN")
        for row in source.execute("""SELECT * FROM sources WHERE raw_path IS NOT NULL
                                     AND archive_at IS NULL ORDER BY id"""):
            url = row["url"]
            if not endpoint(url):
                continue
            stats["candidates"] += 1
            try:
                path, raw = read_source(root, row)
            except (OSError, EOFError, ValueError, TypeError) as exc:
                reason = str(exc) if str(exc) in {
                    "registry_identity", "different_or_unknown_destination", "missing_or_conflicting_receipt",
                    "unverified_path", "source_changed", "missing_document_end",
                } else "invalid_file_or_receipt"
                exclusions[reason] += 1
                continue
            matches = extract_raw(url, raw)
            if not matches:
                exclusions["unmatched_layout"] += 1
                continue
            stats["eligible"] += 1
            hosts.add(url.split("/")[2])
            urls.add(url)
            kinds.update(item["record_type"] for item in matches)
            key = url, row["sha256"], row["captured_at"]
            sql = """SELECT origin, raw_path, complete, archive_at FROM documents
                     WHERE url=? AND sha=? AND captured_at=?"""
            existing = queue.execute(sql, key).fetchall()
            if existing:
                if existing != [(ORIGIN, str(path), 1, None)]:
                    raise ValueError("A different source owns this document identity")
                stats["already_registered"] += 1
            elif index_body:
                index_body(queue, url, raw, path, row["captured_at"], origin=ORIGIN, complete=True)
                if queue.execute(sql, key).fetchall() != [(ORIGIN, str(path), 1, None)]:
                    raise ValueError("Registration verification failed")
                stats["registered"] += 1
            else:
                stats["pending"] += 1
    return dict(applied=bool(index_body), counts=dict(stats), exclusions=dict(exclusions),
                expected_rows=sum(kinds.values()), by_type=dict(kinds),
                distinct_source_urls=len(urls), observed_hosts=len(hosts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Index verified retained evidence offline")
    args = parser.parse_args()
    index_body = None
    if args.apply:
        sys.path.insert(0, str(BASE))
        import autonomous_worker
        if Path(autonomous_worker.__file__).resolve() != (BASE / "autonomous_worker.py").resolve():
            raise RuntimeError("Unexpected source indexer")
        index_body = autonomous_worker.index_body
    print(json.dumps(register(ACQUISITION, STATE, index_body), sort_keys=True))
