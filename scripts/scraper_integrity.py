"""Read-only integrity check of scraper staging, including repeated observations."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from scraper_service import STATE

CHECKS = {
    "orphan_records": """SELECT count(*) FROM records r LEFT JOIN extractions e
        ON e.key=r.extraction_key WHERE e.key IS NULL""",
    "bad_record_metadata": """SELECT count(*) FROM records WHERE
        CASE WHEN json_valid(record_json) THEN
            json_extract(record_json,'$.record_type') IS NOT record_type OR
            json_extract(record_json,'$.source_pointer') IS NOT source_pointer OR record_type IS NULL
        ELSE 1 END""",
    "wrong_output_counts": """SELECT count(*) FROM extractions e LEFT JOIN
        (SELECT extraction_key,count(*) n FROM records GROUP BY extraction_key) r
        ON e.key=r.extraction_key WHERE r.n IS NULL OR e.records IS NOT r.n""",
    "detached_extractions": """SELECT count(*) FROM extractions e LEFT JOIN
        (SELECT DISTINCT extraction_key FROM captures WHERE state='extracted') c
        ON c.extraction_key=e.key WHERE c.extraction_key IS NULL""",
    "bad_capture_links": """SELECT count(*) FROM captures c LEFT JOIN extractions e
        ON e.key=c.extraction_key WHERE
        (c.state='extracted' AND (e.key IS NULL OR c.url IS NOT e.url OR c.sha IS NOT e.sha
            OR c.complete IS NOT 1 OR c.url IS NULL OR c.sha IS NULL))
        OR (c.state IS NOT 'extracted' AND c.extraction_key IS NOT NULL)""",
    "invalid_refresh_targets": """SELECT count(*) FROM refresh_sources r LEFT JOIN captures c
        ON c.id=r.capture_id WHERE c.id IS NULL OR c.url IS NOT r.url OR c.archive_at IS NOT NULL
        OR c.url LIKE 'https://web.archive.org/%' OR c.state IS NOT 'extracted'""",
    "stale_deferrals": """SELECT count(*) FROM captures c JOIN issues i ON c.issue_id=i.id
        WHERE c.state='needs_adapter' AND c.extraction_key IS NULL AND c.error IS NULL
        AND i.state='deferred' AND i.kind='missing_adapter' AND CASE WHEN json_valid(i.decision)
            THEN json_extract(i.decision,'$.action')='defer' ELSE 0 END""",
}


def audit(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        db.execute("BEGIN")
        sqlite_ok = db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        failures = {name: db.execute(sql).fetchone()[0] for name, sql in CHECKS.items()}
        records = db.execute("SELECT count(*) FROM records").fetchone()[0]
        observations = db.execute("SELECT count(*) FROM source_records").fetchone()[0]
        expected = db.execute("""SELECT coalesce(sum(e.records),0) FROM captures c
            JOIN extractions e ON e.key=c.extraction_key WHERE c.state='extracted'""").fetchone()[0]
        failures["observation_count_mismatch"] = abs(expected - observations)
        return {
            "ok": sqlite_ok and records > 0 and not any(failures.values()),
            "sqlite_ok": sqlite_ok, "checks": failures,
            "records": records, "observations": observations,
            "records_by_adapter": dict(db.execute("SELECT adapter,sum(records) FROM extractions GROUP BY adapter")),
            "capture_states": dict(db.execute("SELECT state,count(*) FROM captures GROUP BY state")),
            "refresh_contracts": db.execute("SELECT count(*) FROM refresh_sources").fetchone()[0],
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=STATE / "pipeline.sqlite")
    result = audit(parser.parse_args().database)
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result["ok"] else 1)
