#!/usr/bin/env python3
"""Build the portable research database from the snapshot's retained record tables."""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import sqlite3
import sys
import zlib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECORD_HEADER = ['dataset', 'campus', 'source_file', 'row_number', 'record_id',
                 'entity_id', 'observed_at', 'source_url', 'record_json']
SCHEMA = '''
PRAGMA page_size=16384;
PRAGMA journal_mode=OFF;
PRAGMA synchronous=OFF;
PRAGMA cache_size=-65536;
CREATE TABLE source_files (
  file_id INTEGER PRIMARY KEY, dataset TEXT NOT NULL, campus TEXT, path TEXT NOT NULL UNIQUE,
  source_generated_at TEXT, compressed_bytes INTEGER NOT NULL, row_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE record_blocks (
  block_id INTEGER PRIMARY KEY, first_row INTEGER NOT NULL, row_count INTEGER NOT NULL,
  jsonl_zlib BLOB NOT NULL
);
CREATE TABLE record_index (
  file_id INTEGER NOT NULL REFERENCES source_files, row_number INTEGER NOT NULL,
  campus TEXT, record_id TEXT, entity_id TEXT, observed_at TEXT, source_url TEXT,
  block_id INTEGER NOT NULL REFERENCES record_blocks, PRIMARY KEY (file_id, row_number)
) WITHOUT ROWID;
CREATE VIEW records AS
SELECT f.dataset, coalesce(r.campus, f.campus) AS campus, f.path AS source_file,
       r.row_number, r.record_id, r.entity_id, r.observed_at, r.source_url,
       r.block_id, f.file_id
FROM record_index r JOIN source_files f USING (file_id);
CREATE TABLE places (
  campus TEXT NOT NULL, property_id TEXT NOT NULL, name TEXT,
  address TEXT, url TEXT, housing_type TEXT, in_finder INTEGER NOT NULL,
  record_json TEXT NOT NULL, PRIMARY KEY(campus,property_id)
);
CREATE TABLE room_quotes (
  campus TEXT NOT NULL, property_id TEXT NOT NULL, quote_id TEXT,
  amount REAL, payer_basis TEXT, payment_period TEXT, payment_count INTEGER,
  lease_dates TEXT, checked_at TEXT, source_url TEXT, record_json TEXT NOT NULL,
  FOREIGN KEY(campus,property_id) REFERENCES places(campus,property_id)
);
CREATE INDEX quotes_property ON room_quotes(campus,property_id);
'''


def inventory(root):
    for path in sorted((root / 'data/raw').rglob('*')):
        if not path.is_file() or path.name.startswith('.') or path.name.endswith('.tmp'):
            continue
        relative = path.relative_to(root).as_posix()
        lane, family, *_ = path.relative_to(root / 'data/raw').parts
        campus, observed = None, None
        if lane == 'published':
            campus = family
            family = 'published_finder' if path.name == 'finder.json.gz' else 'published_release'
            if path.with_name('release.json').is_file():
                version = json.loads(path.with_name('release.json').read_text())
                observed = version.get('built_at', version.get('builtAt'))
        elif lane == 'acquisition':
            campus = family
            family = path.relative_to(root / 'data/raw').parts[2]
        yield family, campus, relative, observed, path.stat().st_size


def add_places(db, root):
    tables = root / 'data/tables'
    for table, opener, path, columns in (
        ('places', open, tables / 'places.csv', 8),
        ('room_quotes', gzip.open, tables / 'room_quotes.csv.gz', 11),
    ):
        with opener(path, 'rt', encoding='utf-8', newline='') as source:
            reader = csv.reader(source)
            header = next(reader)
            if header != [row[1] for row in db.execute(f'PRAGMA table_info({table})')]:
                raise ValueError(f'Unexpected {path.name} header')
            db.executemany(f'INSERT INTO {table} VALUES ({",".join(["?"] * columns)})',
                           (tuple(value if value else None for value in row) for row in reader))


class RecordBlocks:
    def __init__(self, db):
        self.db = db
        self.file_id = None
        self.rows = []
        self.jsonl = bytearray()

    def add(self, file_id, row_number, campus, record_id, entity_id, observed_at, source_url, payload):
        if self.file_id != file_id or len(self.rows) >= 256 or len(self.jsonl) >= 1_048_576:
            self.flush()
        self.file_id = file_id
        self.rows.append((file_id, row_number, campus, record_id, entity_id, observed_at, source_url))
        self.jsonl.extend(payload.encode('utf-8'))
        self.jsonl.append(10)

    def flush(self):
        if not self.rows:
            return
        block_id = self.db.execute('INSERT INTO record_blocks(first_row,row_count,jsonl_zlib) VALUES (?,?,?)',
                                   (self.rows[0][1], len(self.rows), zlib.compress(self.jsonl, 4))).lastrowid
        self.db.executemany('INSERT INTO record_index VALUES (?,?,?,?,?,?,?,?)',
                            ((*row, block_id) for row in self.rows))
        self.rows.clear()
        self.jsonl.clear()


def import_tables(db, root, files):
    blocks = RecordBlocks(db)
    counts = Counter()
    file_counts = Counter()
    csv.field_size_limit(min(sys.maxsize, 2**31 - 1))
    for table in sorted((root / 'data/tables').glob('*.csv.gz')):
        if table.name == 'room_quotes.csv.gz':
            continue
        dataset = table.name.removesuffix('.csv.gz')
        with gzip.open(table, 'rt', encoding='utf-8', newline='') as source:
            reader = csv.reader(source)
            if next(reader) != RECORD_HEADER:
                raise ValueError(f'Unexpected {table.name} header')
            for family, campus, path, number, rid, entity, observed, url, payload in reader:
                if family != dataset:
                    raise ValueError(f'Unexpected dataset {family} in {table.name}')
                file_id, file_family, default_campus = files[path]
                file_counts[file_id] += 1
                row_number = int(number)
                if row_number != file_counts[file_id] or file_family != family:
                    raise ValueError(f'Inconsistent record order or family for {path} row {number}')
                blocks.add(file_id, row_number, campus if campus != default_campus and campus else None,
                           rid or None, entity or None, observed or None, url or None, payload)
                counts[family] += 1
        blocks.flush()
        db.commit()
        print(f'{dataset}: {counts[dataset]:,} SQLite records', flush=True)
    db.executemany('UPDATE source_files SET row_count=? WHERE file_id=?',
                   ((count, file_id) for file_id, count in file_counts.items()))
    return counts


def import_finders(db, root, files):
    blocks = RecordBlocks(db)
    total = 0
    for path, (file_id, family, campus) in files.items():
        if family != 'published_finder':
            continue
        with gzip.open(root / path, 'rt', encoding='utf-8') as f:
            places = json.load(f)['places']
        for number, place in enumerate(places, 1):
            property_id = place['id']
            payload = json.dumps(place, ensure_ascii=False, separators=(',', ':'))
            blocks.add(file_id, number, None, property_id, property_id, None, None, payload)
        blocks.flush()
        db.execute('UPDATE source_files SET row_count=? WHERE file_id=?', (len(places), file_id))
        total += len(places)
    return total


def build(root, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + '.tmp')
    if temporary.exists():
        raise RuntimeError(f'Remove or rename the incomplete database at {temporary}')
    with sqlite3.connect(temporary) as db:
        db.executescript(SCHEMA)
        db.executemany('INSERT INTO source_files(dataset,campus,path,source_generated_at,compressed_bytes) VALUES (?,?,?,?,?)',
                       inventory(root))
        files = {path: (file_id, dataset, campus) for file_id, dataset, campus, path in
                 db.execute('SELECT file_id,dataset,campus,path FROM source_files')}
        add_places(db, root)
        counts = import_tables(db, root, files)
        counts['published_finder'] = import_finders(db, root, files)
        db.executescript('''
          CREATE INDEX source_dataset ON source_files(dataset,campus);
          CREATE INDEX record_entity ON record_index(entity_id,file_id) WHERE entity_id IS NOT NULL;
          CREATE INDEX record_identifier ON record_index(record_id,file_id) WHERE record_id IS NOT NULL;
          ANALYZE;
        ''')
        if db.execute('PRAGMA quick_check').fetchone() != ('ok',) or db.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('SQLite integrity check failed')
        by_source = dict(db.execute('SELECT file_id,count(*) FROM record_index GROUP BY file_id'))
        if any(count != by_source.get(file_id, 0) for file_id, count in
               db.execute('SELECT file_id,row_count FROM source_files')):
            raise ValueError('SQLite source row accounting failed')
        db.row_factory = sqlite3.Row
        manifest_files = [dict(row) for row in db.execute('''
            SELECT dataset,campus,path,source_generated_at,compressed_bytes,row_count
            FROM source_files ORDER BY path''')]
        counts = dict(places=db.execute('SELECT count(*) FROM places').fetchone()[0],
                      finder_places=db.execute('SELECT count(*) FROM places WHERE in_finder=1').fetchone()[0],
                      room_quotes=db.execute('SELECT count(*) FROM room_quotes').fetchone()[0],
                      campuses=db.execute('SELECT count(DISTINCT campus) FROM places').fetchone()[0],
                      indexed_records=sum(counts.values()), source_files=len(manifest_files),
                      dataset_families=len({row['dataset'] for row in manifest_files}),
                      by_dataset=dict(sorted(counts.items())))
    db.close()
    temporary.replace(output)
    return {'schema_version': '2.0', 'snapshot_at': datetime.now(timezone.utc).isoformat(),
            'counts': counts, 'files': manifest_files}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    manifest = build(args.root, args.output or args.root / '.build/field-guide.sqlite')
    path = args.root / 'data/manifest.json'
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)
    print(json.dumps(manifest['counts']), flush=True)


if __name__ == '__main__':
    main()
