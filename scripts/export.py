#!/usr/bin/env python3
"""Export Field Guide's public and collected structured data using Python 3 only.

Raw documents keep their original structure. The database/CSV layer indexes records
without requiring a price classification, complete lease, or resolved source conflict.
"""
import argparse
import csv
import gzip
import hashlib
import io
import json
import re
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

CAMPUS_HOSTS = {
    'utaustin': 'utaustin.guide', 'collegestation': 'collegestation.guide',
    'lubbock': 'lubbock.guide', 'sanmarcos': 'sanmarcos.guide',
    'denton': 'denton.guide', 'orlando': 'orlandocampus.guide',
    'westlafayette': 'westlafayette.guide', 'storrs': 'storrs.guide',
    'urbanachampaign': 'urbanachampaign.guide', 'westwood': 'westwood.guide',
}
FAMILIES = '''acs_rent athletics_schedules austin_affordable austin_appraisal
austin_fees austin_permits basics building_facts buildings calendar_feeds
calendar_history campus_money campus_price_history campus_services catalog_history
cds changes civic class_profiles classrooms clery clubs_engage course_paths
course_reliability courses_thecb crashes credit_exam dates deadlines degree_engine
dev_pipeline dining_hours employers entitlements events events_v2 exams extension
final_exams flood gbfs grades grades_licenses gtfs hall_rates hall_years history
hours housing housing_extract housing_facts housing_public inspections jobs key_dates
landlords learning_resources lease_fineprint market_signals materials niche_conferences
niche_fire_logs niche_incubators niche_inspections niche_internships niche_policies
niche_public_tests niche_summer_programs noise_bands nutrition offering_history
opportunities osm_commute outcomes ownership pilot_courses pilot_facts pilot_insight
pilot_rents platforms policy_rules power prices prof_schools projects regents
rent_history rentcontext research rooms_tickets safety schedule_layer schedules
sections services skills syllabi syllabus_intel transfer transfer_six transit_time
true_cost tuition_fees tx_insight ut_campus_money ut_coursedocs ut_deadlines
ut_housing_facts ut_housing_public ut_safety_mobility w5_exam_sections walkgrade water'''.split()
ROW_KEYS = ['records', 'properties', 'buildings', 'courses', 'sections',
            'inspections', 'observations', 'entries', 'items', 'events', 'rows',
            'results', 'programs', 'places', 'plans']
INDEX_COLUMNS = ['dataset', 'campus', 'source_file', 'row_number', 'record_id',
                 'entity_id', 'observed_at', 'source_url', 'record_json']
# Citywide permit bodies include every Austin permit, beyond the housing roster.
# Preserve them in raw files/CSV without duplicating several GB in the portable DB.
RAW_ONLY_FAMILIES = {'austin_permits'}

def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))

def scalar(value):
    return value if isinstance(value, (str, int, float, bool)) else None

def first_scalar(record, keys):
    for key in keys:
        value = scalar(record.get(key))
        if value is not None and value != '':
            return str(value)
    return None

def source_url(record):
    url = first_scalar(record, ['source_url', 'sourceUrl', 'url', 'priceSource', 'citation_url'])
    if url:
        return url
    source = record.get('source')
    if isinstance(source, dict):
        return first_scalar(source, ['url', 'source_url'])
    if isinstance(source, str) and source.startswith('http'):
        return source
    return None

def gzip_text(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    return io.TextIOWrapper(gzip.GzipFile(filename=str(path), mode='wb', mtime=0), encoding='utf-8', newline='')

def read_json(path):
    opener = gzip.open if path.name.endswith('.gz') else open
    with opener(path, 'rt', encoding='utf-8-sig') as f:
        return json.load(f)

def campus_from_path(path):
    name = path.name.lower()
    return next((c for c in CAMPUS_HOSTS if name.startswith(c)), '')

def stable_copy(source, target):
    """Copy once; detect an input replaced during a read without locking its owner."""
    before = source.stat()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.tmp')
    if source.name.endswith('.gz'):
        shutil.copyfile(source, temporary)
    else:
        with source.open('rb') as src, temporary.open('wb') as raw:
            with gzip.GzipFile(filename='', fileobj=raw, mode='wb', mtime=0) as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        temporary.unlink()
        raise RuntimeError('Input changed during snapshot: ' + str(source))
    temporary.replace(target)
    return before.st_size

def iter_rows(path):
    """Yield source-level rows; nested structures remain available in record_json."""
    name = path.name.removesuffix('.gz')
    opener = gzip.open if path.name.endswith('.gz') else open
    if name.endswith('.jsonl'):
        with opener(path, 'rt', encoding='utf-8-sig') as f:
            for line in f:
                if line.strip():
                    value = json.loads(line)
                    if isinstance(value, dict):
                        yield value
                    else:
                        yield {'value': value}
        return
    if name.endswith(('.csv', '.tsv')):
        with opener(path, 'rt', encoding='utf-8-sig', newline='') as f:
            yield from csv.DictReader(f, delimiter='\t' if name.endswith('.tsv') else ',')
        return
    value = read_json(path)
    if isinstance(value, list):
        for row in value:
            yield row if isinstance(row, dict) else {'value': row}
    elif isinstance(value, dict):
        key = next((k for k in ROW_KEYS if isinstance(value.get(k), list)), None)
        if key:
            for row in value[key]:
                yield row if isinstance(row, dict) else {'value': row}
        elif path.name not in ('manifest.json.gz', 'meta.json.gz', 'licenses.json.gz'):
            yield value

def prepare_database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    db = sqlite3.connect(path, timeout=60)
    db.executescript('''
        PRAGMA journal_mode=OFF;
        PRAGMA synchronous=OFF;
        CREATE TABLE records (
          dataset TEXT NOT NULL, campus TEXT, source_file TEXT NOT NULL,
          row_number INTEGER NOT NULL, record_id TEXT, entity_id TEXT,
          observed_at TEXT, source_url TEXT, record_json TEXT NOT NULL,
          PRIMARY KEY (source_file, row_number));
        CREATE TABLE places (
          campus TEXT NOT NULL, property_id TEXT NOT NULL, name TEXT,
          address TEXT, url TEXT, housing_type TEXT, in_finder INTEGER,
          record_json TEXT NOT NULL, PRIMARY KEY(campus,property_id));
        CREATE TABLE room_quotes (
          campus TEXT NOT NULL, property_id TEXT NOT NULL, quote_id TEXT,
          amount REAL, payer_basis TEXT, payment_period TEXT, payment_count INTEGER,
          lease_dates TEXT, checked_at TEXT, source_url TEXT, record_json TEXT NOT NULL);
        CREATE TABLE source_files (
          dataset TEXT NOT NULL, campus TEXT, path TEXT PRIMARY KEY,
          original_bytes INTEGER, compressed_bytes INTEGER, row_count INTEGER,
          source_generated_at TEXT, snapshot_at TEXT NOT NULL);
    ''')
    return db

def import_source(db, root, relative, dataset, input_bytes, snapshot_at, csv_writer):
    path = root / relative
    campus = campus_from_path(path)
    count = 0
    generated = None
    if path.name.endswith(('.json.gz', '.geojson.gz')):
        data = read_json(path)
        if isinstance(data, dict):
            generated = first_scalar(data, ['generated_at', 'captured_at', 'as_of', 'built_at'])
            campus = scalar(data.get('campus')) or campus
        del data
    for i, record in enumerate(iter_rows(path), 1):
        row_campus = scalar(record.get('campus')) or campus
        rid = first_scalar(record, ['observation_id', 'record_id', 'id', 'key', 'crn', 'CRN'])
        entity = first_scalar(record, ['property_id', 'building_id', 'course_id', 'course', 'id'])
        observed = first_scalar(record, ['observed_at', 'captured_at', 'checked_at', 'checkedAt', 'date', 'timestamp'])
        row = [dataset, row_campus, relative.as_posix(), i, rid, entity,
               observed, source_url(record), dump(record)]
        if dataset not in RAW_ONLY_FAMILIES:
            db.execute('INSERT INTO records VALUES (?,?,?,?,?,?,?,?,?)', row)
        csv_writer.writerow(row)
        count += 1
    entry = dict(dataset=dataset, campus=campus, path=relative.as_posix(),
                 original_bytes=input_bytes, compressed_bytes=path.stat().st_size,
                 row_count=count, source_generated_at=generated, snapshot_at=snapshot_at)
    db.execute('INSERT INTO source_files VALUES (?,?,?,?,?,?,?,?)', list(entry.values()))
    return entry

def export_places(db, out, live, audits):
    registry = {}
    for campus, host in CAMPUS_HOSTS.items():
        assets = live / campus / 'assets'
        folder = 'housing/finder' if campus == 'utaustin' else 'assets/fg/finder'
        data = read_json(assets / folder / 'places.json')
        for p in data['places']:
            pid = p['id']
            href = p.get('href', '')
            row = dict(campus=campus, property_id=pid, name=p.get('name'),
                       address=p.get('addr'), url='https://' + host + href,
                       housing_type=p.get('kind'), in_finder=1, record_json=dump(p))
            registry[campus, pid] = row
            for room in p.get('rooms', []):
                db.execute('INSERT INTO room_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                           (campus, pid, str(room.get('id', '')), room.get('price'),
                            room.get('basis'), room.get('periodKind', room.get('unit')),
                            room.get('count'), room.get('dates'), room.get('checkedAt'),
                            source_url(room), dump(room)))
    for campus, filename in [('utaustin', 'published-housing.csv'),
                             ('collegestation', 'properties.csv')]:
        with (audits / campus / filename).open(newline='') as f:
            for r in csv.DictReader(f):
                pid = r.get('property_id', r.get('id'))
                if (campus, pid) in registry:
                    continue
                registry[campus, pid] = dict(
                    campus=campus, property_id=pid, name=r.get('property_name', r.get('name')),
                    address=r.get('address'), url=r.get('url'),
                    housing_type=r.get('housing_type', r.get('kind')), in_finder=0,
                    record_json=dump(r))
    fields = ['campus', 'property_id', 'name', 'address', 'url', 'housing_type', 'in_finder', 'record_json']
    with (out / 'data/tables/places.csv').open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for key in sorted(registry):
            row = registry[key]
            writer.writerow(row)
            db.execute('INSERT INTO places VALUES (?,?,?,?,?,?,?,?)', list(row.values()))
    with gzip_text(out / 'data/tables/room_quotes.csv.gz') as f:
        writer = csv.writer(f)
        cursor = db.execute('SELECT * FROM room_quotes')
        writer.writerow([x[0] for x in cursor.description])
        writer.writerows(cursor)
    return len(registry)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--feeds', type=Path, required=True)
    parser.add_argument('--live', type=Path, required=True)
    parser.add_argument('--audits', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--families', nargs='+', default=FAMILIES)
    parser.add_argument('--skip-record-index', action='store_true')
    args = parser.parse_args()
    out = args.output.resolve()
    stamp = datetime.now(timezone.utc).isoformat()
    (out / 'data/tables').mkdir(parents=True, exist_ok=True)
    db = prepare_database(out / '.build/field-guide.sqlite')
    manifest, failures = [], []
    place_count = export_places(db, out, args.live, args.audits)
    for campus in CAMPUS_HOSTS:
        assets = args.live / campus / 'assets'
        source = assets / ('housing/finder/places.json' if campus == 'utaustin' else 'assets/fg/finder/places.json')
        relative = Path('data/raw/published') / campus / 'finder.json.gz'
        original_bytes = stable_copy(source, out / relative)
        version = read_json(assets / '_version.json')
        version_file = out / 'data/raw/published' / campus / 'release.json'
        version_file.write_text(json.dumps(version, indent=2) + '\n')
        manifest.append(dict(dataset='published_finder', campus=campus, path=relative.as_posix(),
                             original_bytes=original_bytes, compressed_bytes=(out / relative).stat().st_size,
                             row_count=len(read_json(source)['places']),
                             source_generated_at=version.get('built_at'), snapshot_at=stamp))
    for family in args.families:
        source_dir = args.feeds / family
        if not source_dir.is_dir():
            continue
        files = [p for p in sorted(source_dir.iterdir()) if p.is_file() and
                 p.name.endswith(('.json', '.jsonl', '.jsonl.gz', '.json.gz', '.csv', '.tsv', '.geojson'))]
        table_path = out / 'data/tables' / (family + '.csv.gz')
        family_count = 0
        with gzip_text(table_path) as table:
            writer = csv.writer(table)
            writer.writerow(INDEX_COLUMNS)
            for source in files:
                filename = source.name if source.name.endswith('.gz') else source.name + '.gz'
                relative = Path('data/raw/collected') / family / filename
                try:
                    size = stable_copy(source, out / relative)
                    if args.skip_record_index:
                        continue
                    entry = import_source(db, out, relative, family, size, stamp, writer)
                    manifest.append(entry)
                    family_count += entry['row_count']
                except Exception as error:
                    failures.append(dict(dataset=family, file=source.name, error=str(error)))
        db.commit()
        print(f'{family}: {len(files)} source files, {family_count:,} indexed records', flush=True)
    db.executescript('''CREATE INDEX records_dataset_campus ON records(dataset,campus);
                       CREATE INDEX records_entity ON records(campus,entity_id);
                       CREATE INDEX quotes_property ON room_quotes(campus,property_id);''')
    db.commit()
    assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    counts = dict(places=place_count,
                  finder_places=db.execute('SELECT COUNT(*) FROM places WHERE in_finder=1').fetchone()[0],
                  room_quotes=db.execute('SELECT COUNT(*) FROM room_quotes').fetchone()[0],
                  indexed_records=db.execute('SELECT COUNT(*) FROM records').fetchone()[0],
                  source_files=len(manifest), dataset_families=len(set(x['dataset'] for x in manifest)))
    counts['by_campus'] = {c: db.execute('SELECT COUNT(*) FROM places WHERE campus=?', (c,)).fetchone()[0]
                           for c in CAMPUS_HOSTS}
    counts['by_dataset'] = dict(db.execute('SELECT dataset,COUNT(*) FROM records GROUP BY dataset'))
    db.close()
    (out / 'data/manifest.json').write_text(json.dumps(dict(
        schema_version='1.0', snapshot_at=stamp, counts=counts, files=manifest,
        sqlite_raw_only_families=sorted(RAW_ONLY_FAMILIES), snapshot_failures=failures), indent=2) + '\n')
    print(json.dumps(dict(snapshot_at=stamp, counts=counts, failures=failures)), flush=True)
    if failures:
        raise SystemExit(2)

if __name__ == '__main__':
    main()
