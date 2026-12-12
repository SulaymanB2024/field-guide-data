"""One-off, offline replay of complete ACC JSON held in the collector's text index."""
import argparse
from collections import Counter
from contextlib import closing
import gzip
import json
import os
from pathlib import Path
import sqlite3
import tempfile

import scraper_supervisor as s
from scraper_acc import PREFIX, acc_records, acc_url


def recover(source, row):
    # The FTS rowid is an optimization, not proof of document identity.
    document = source.execute('''SELECT f.body FROM documents d
        JOIN search f ON f.rowid=d.id AND f.doc_id=d.id
        WHERE d.id=? AND d.url=? AND d.sha=? AND d.complete=1
        AND d.captured_at IS ? AND d.archive_at IS ? AND d.raw_path=?
        AND length(CAST(f.body AS BLOB))<=?''',
        (row['id'], row['url'], row['sha'], row['captured_at'], row['archive_at'],
         row['raw_path'], s.LIMIT)).fetchone()
    if not document or not isinstance(document[0], str):
        raise ValueError('No matching complete indexed document')
    body = document[0]
    # Early indexers decoded &nbsp; inside JSON. Accept only the original digest.
    for candidate in (body, body.replace('\xa0', '&nbsp;')):
        raw = candidate.encode('utf-8')
        if len(raw) <= s.LIMIT and s.digest(raw) == row['sha']:
            return raw
    raise ValueError('Index does not reproduce the original SHA-256')


def restore(root, row, raw):
    path = Path(row['raw_path'])
    expected = root.resolve() / 'captures' / s.digest(row['url'])
    if (not path.is_absolute() or path.resolve() != path or path.parent.parent.parent != expected
            or path.parent.name != 'raw' or not path.parent.parent.name.isdecimal()
            or path.name != row['sha'] + '.gz' or s.digest(raw) != row['sha']):
        raise ValueError('Unexpected saved capture destination or digest')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Atomic create, never replace a collector file.
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(gzip.compress(raw, mtime=0))
        tmp.flush()
        os.link(tmp.name, path)
    if s.read_body(row) != raw:
        raise ValueError('Restored body failed verification')


def replay(root, apply=False):
    totals = Counter()
    failures = []
    mode = 'rw' if apply else 'ro'
    with closing(sqlite3.connect((root / 'pipeline.sqlite').as_uri() + '?mode=' + mode,
                                 uri=True, timeout=10)) as d, closing(sqlite3.connect(
            (root / 'queue.sqlite').as_uri() + '?mode=ro', uri=True, timeout=10)) as source:
        d.row_factory = sqlite3.Row
        candidates = d.execute('''SELECT c.* FROM captures c JOIN issues i ON i.id=c.issue_id
            WHERE c.state='needs_adapter' AND c.complete=1 AND c.url GLOB ?
            AND i.state='engineering' AND i.kind='missing_adapter'
            AND NOT EXISTS (SELECT 1 FROM adapters WHERE url_prefix=c.url)
            ORDER BY c.id''', (PREFIX + '*',)).fetchall()
        for row in candidates:
            if not acc_url(row['url']):
                continue
            totals['candidates'] += 1
            try:
                missing = not Path(row['raw_path']).exists()
                raw = recover(source, row) if missing else s.read_body(row)
                output = acc_records(raw, row['url'])
                if apply:
                    if missing:
                        restore(root, row, raw)
                    d.execute('BEGIN IMMEDIATE')
                    current = d.execute('''SELECT c.* FROM captures c JOIN issues i ON i.id=c.issue_id
                        WHERE c.id=? AND i.state='engineering' AND i.kind='missing_adapter'
                        AND NOT EXISTS (SELECT 1 FROM adapters WHERE url_prefix=c.url)''',
                        (row['id'],)).fetchone()
                    if current != row:
                        raise ValueError('Capture or adapter assignment changed during replay')
                    s.extraction(d, row, raw, schedule_refresh=False)
                totals['verified'] += 1
                totals['from_index'] += int(missing)
                totals.update(item['record_type'] for item in output)
            except (OSError, ValueError, sqlite3.Error) as error:
                d.rollback()
                failures.append({'capture_id': row['id'], 'error': str(error)[:180]})
    return {'applied': apply, 'counts': dict(totals), 'failed': len(failures), 'examples': failures[:10]}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Restore verified originals and load source rows')
    args = parser.parse_args()
    report = replay(s.STATE, args.apply)
    print(json.dumps(report, sort_keys=True))
    raise SystemExit(int(bool(report['failed'])))
