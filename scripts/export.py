#!/usr/bin/env python3
"""Export Field Guide's public and collected structured data using Python 3 only.

Raw documents keep their original structure. The database/CSV layer indexes records
without requiring a price classification, complete lease, or resolved source conflict.
"""
import argparse
import csv
import gzip
import io
import json
import re
import shutil
import sqlite3
from pathlib import Path

from public_payload import REVIEWED_FAMILIES, prepare as prepare_public_payload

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
STRUCTURED_SUFFIXES = ('.json', '.jsonl', '.jsonl.gz', '.json.gz', '.csv', '.csv.gz',
                       '.tsv', '.tsv.gz', '.geojson', '.geojson.gz')
SUPPLEMENTAL_FAMILIES = ('abroad_grad', 'campus_news', 'cc_inventory', 'city311', 'eia_api',
                         'forms', 'ids', 'investigations', 'w5_student_evidence')
LOGGER_SERIES = ('capmetro-vehicles', 'lubbock-registration', 'tamu-garages',
                 'tamu-registration', 'ut-dining', 'ut-garages', 'waitz',
                 'westlafayette-registration-202720', 'westwood-registration-27S',
                 'westwood-registration-27W')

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
    return next((campus for campus in CAMPUS_HOSTS
                 if any(campus in part.lower() for part in path.parts)), '')

def stable_copy(source, target):
    """Copy once; detect an input replaced during a read without locking its owner."""
    before = source.stat()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.tmp')
    if source.name.endswith('.gz'):
        shutil.copyfile(source, temporary)
    else:
        with source.open('rb') as src, temporary.open('wb') as raw:
            with gzip.GzipFile(filename='', fileobj=raw, mode='wb', compresslevel=4, mtime=0) as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        temporary.unlink()
        raise RuntimeError('Input changed during snapshot: ' + str(source))
    temporary.replace(target)
    return before.st_size

def iter_rows(path, document=None):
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
    value = read_json(path) if document is None else document
    if isinstance(value, list):
        for row in value:
            yield row if isinstance(row, dict) else {'value': row}
    elif isinstance(value, dict):
        key = next((k for k in ROW_KEYS if isinstance(value.get(k), list)), None)
        if key:
            for row in value[key]:
                yield row if isinstance(row, dict) else {'value': row}
        elif name.startswith('academics--') and isinstance(value.get('courses'), dict):
            for course, row in value['courses'].items():
                yield {'course_key': course, **row}
        elif name.startswith('class-sections') and isinstance(value.get('terms'), list):
            for term in value['terms']:
                for section in term.get('sections', []):
                    yield {'term_code': term['code'], 'term_name': term['name'], **section}
        elif path.name not in ('manifest.json.gz', 'meta.json.gz', 'licenses.json.gz'):
            yield value

def write_records(out, relative, dataset, writer, campus=''):
    path = out / relative
    if not path.name.endswith(STRUCTURED_SUFFIXES):
        return 0
    document = None
    if path.name.endswith(('.json.gz', '.geojson.gz')):
        document = read_json(path)
        if isinstance(document, dict):
            campus = scalar(document.get('campus')) or campus
    count = 0
    for number, record in enumerate(iter_rows(path, document), 1):
        row_campus = scalar(record.get('campus')) or campus
        rid = first_scalar(record, ['observation_id', 'record_id', 'source_unit_uuid', 'id', 'key', 'crn', 'CRN'])
        entity = first_scalar(record, ['property_id', 'canonical_property_id', 'collector_property_id',
                                       'building_id', 'course_id', 'course_key',
                                       'course', 'entity_key', 'location_id', 'code', 'id'])
        observed = first_scalar(record, ['observed_at', 'captured_at', 'checked_at', 'checkedAt',
                                         'checkedOn', 'date', 'timestamp', 'retrieved_at'])
        writer.writerow([dataset, row_campus, relative.as_posix(), number, rid, entity,
                         observed, source_url(record), dump(record)])
        count += 1
    return count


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

def acceptable(path):
    return path.is_file() and not path.name.startswith('.') and path.name.endswith(STRUCTURED_SUFFIXES)


def discovered_files(feeds, audits, families):
    groups = {}

    def add(dataset, root, source, prefix):
        relative = prefix / source.relative_to(root)
        if not relative.name.endswith(('.gz', '.zip')):
            relative = relative.with_name(relative.name + '.gz')
        groups.setdefault(dataset, []).append((source, relative))

    if feeds:
        collected = Path('data/raw/collected')
        for family in families:
            directory = feeds / family
            for source in sorted(directory.glob('*')):
                if acceptable(source) and source.name != 'checkpoint.json':
                    add(family, directory, source, collected / family)
            for location in ('history', 'backfill'):
                for source in sorted((directory / location).rglob('*')):
                    if acceptable(source):
                        add(family, directory, source, collected / family)
        if 'gtfs' in families:
            directory = feeds / 'gtfs'
            for source in sorted((directory / 'zips').glob('*.zip')):
                add('gtfs', directory, source, collected / 'gtfs')
        if 'capmetro-rt' in families:
            directory = feeds / 'capmetro-rt'
            for source in sorted(directory.rglob('*')):
                if not source.is_file():
                    continue
                if source.name.endswith(('.pb.gz', '.zip')) and source.parent.name != 'fixtures':
                    add('capmetro-rt', directory, source, collected / 'capmetro-rt')
        if 'loggers' in families:
            directory = feeds / 'loggers'
            for series in LOGGER_SERIES:
                for source in sorted((directory / series).glob('*.jsonl*')):
                    if acceptable(source):
                        if source.suffix == '.jsonl' and source.with_suffix('.jsonl.gz').is_file():
                            relative = Path(series) / 'uncompressed-segments' / (source.name + '.gz')
                            groups.setdefault('loggers', []).append((source, collected / 'loggers' / relative))
                        else:
                            add('loggers', directory, source, collected / 'loggers')
        for family in ('austin_appraisal', 'austin_permits'):
            if family not in families:
                continue
            directory = feeds / family
            for location in ('raw', 'year_raw'):
                for source in sorted((directory / location).glob('*.gz')):
                    add(family, directory, source, collected / family)
        if 'clery' in families:
            directory = feeds / 'clery'
            for source in sorted((directory / '_raw').glob('*.json')):
                add('clery', directory, source, collected / 'clery')

    if audits:
        acquisition = Path('data/raw/acquisition')
        ut = audits / 'utaustin/acquisition/batches'
        ut_snapshots = sorted(ut.glob('batch-*-consistent-snapshot'))
        if ut_snapshots:
            latest = ut_snapshots[-1]
            for source in sorted(latest.glob('*')):
                if acceptable(source):
                    add('ut_acquisition', ut, source, acquisition / 'utaustin/ut_acquisition')
        for source in sorted((ut / 'exact-units').glob('*')):
            if acceptable(source):
                # Source CSV is the alternate encoding. Index the equivalent JSONL once.
                family = 'ut_exact_units' if '.jsonl' in source.name else 'ut_exact_units_formats'
                add(family, ut, source, acquisition / 'utaustin' / family)
        tamu = audits / 'collegestation/acquisition'
        batches = tamu / 'batches'
        latest = sorted(batches.glob('batch-*-primary-snapshot.jsonl.gz'))
        if latest:
            source = latest[-1]
            add('tamu_acquisition', batches, source, acquisition / 'collegestation/tamu_acquisition')
            summary = source.with_name(source.name.removesuffix('.gz') + '.summary.json')
            if summary.is_file():
                add('tamu_acquisition', batches, summary, acquisition / 'collegestation/tamu_acquisition')
        primary_payloads = sorted(batches.glob('publisher-structured-primary-*.jsonl.gz'))
        if primary_payloads:
            source = primary_payloads[-1]
            prefix = acquisition / 'collegestation/tamu_publisher_payloads'
            add('tamu_publisher_payloads', batches, source, prefix)
            summary = source.with_name(source.name.removesuffix('.gz') + '.summary.json')
            if summary.is_file():
                add('tamu_publisher_payloads', batches, summary, prefix)
        policy = batches / 'batch-01-policy-candidates.jsonl'
        if policy.is_file():
            add('tamu_policy_candidates', batches, policy,
                acquisition / 'collegestation/tamu_policy_candidates')
        baseline = tamu / 'public-baseline'
        for source in sorted(baseline.glob('*')):
            if acceptable(source):
                add('tamu_published_baseline', baseline, source,
                    acquisition / 'collegestation/tamu_published_baseline')
        academic = tamu / 'academic'
        for source in sorted(academic.rglob('*')):
            if acceptable(source):
                add('tamu_academic', academic, source, acquisition / 'collegestation/tamu_academic')
    return groups


def snapshot_published(out, live, audits):
    if audits is None:
        raise ValueError('--live requires --audits for supplemental published registries')
    (out / 'data/tables').mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(':memory:') as db:
        from build_database import SCHEMA
        db.executescript(SCHEMA)
        export_places(db, out, live, audits)
    for campus in CAMPUS_HOSTS:
        assets = live / campus / 'assets'
        filename = 'housing/finder/places.json' if campus == 'utaustin' else 'assets/fg/finder/places.json'
        target = out / 'data/raw/published' / campus
        stable_copy(assets / filename, target / 'finder.json.gz')
        shutil.copyfile(assets / '_version.json', target / 'release.json')


def strip_withheld_schedule_link(path):
    """Preserve the institution's course row while removing an excluded rating-site link."""
    ratings_link = re.compile(r'https?://[^\s<>"\']*ratemyprofessors\.com[^\s<>"\']*', re.I)
    temporary = path.with_name(path.name + '.public')
    with gzip.open(path, 'rt', encoding='utf-8') as source, gzip_text(temporary) as target:
        for line in source:
            if 'ratemyprofessors.com' in line.lower():
                record = json.loads(line)
                record['notes'] = ratings_link.sub('[link omitted]', record['notes'])
                line = dump(record) + '\n'
            target.write(line)
    temporary.replace(path)


def export(out, groups, reuse, reindex=False):
    tables = out / 'data/tables'
    tables.mkdir(parents=True, exist_ok=True)
    csv.field_size_limit(2**31 - 1)
    for dataset, files in sorted(groups.items()):
        table = tables / (dataset + '.csv.gz')
        old_paths = set()
        if reuse and not reindex and dataset in FAMILIES and table.is_file():
            old_root = out / 'data/raw/collected' / dataset
            old_paths = {p.relative_to(out) for p in old_root.glob('*.gz')}
        pending = [(s, r) for s, r in files if r not in old_paths]
        if not pending:
            continue
        temporary = table.with_name(table.name + '.tmp')
        count = 0
        if old_paths:
            shutil.copyfile(table, temporary)
            mode = 'ab'  # concatenated gzip members, one CSV header
        else:
            mode = 'wb'
        with gzip.open(temporary, mode, compresslevel=4) as binary:
            with io.TextIOWrapper(binary, encoding='utf-8', newline='') as stream:
                writer = csv.writer(stream)
                if not old_paths:
                    writer.writerow(INDEX_COLUMNS)
                for source, relative in pending:
                    target = out / relative
                    if not (reuse and target.is_file()):
                        if source.name.endswith('.zip'):
                            target.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(source, target)
                        else:
                            stable_copy(source, target)
                    if dataset in REVIEWED_FAMILIES and target.name.endswith(STRUCTURED_SUFFIXES):
                        prepare_public_payload(target)
                    if relative == Path('data/raw/collected/schedules/storrs.jsonl.gz'):
                        strip_withheld_schedule_link(target)
                    if dataset == 'ut_exact_units_formats' or 'summary' in source.name.lower():
                        continue
                    count += write_records(out, relative, dataset, writer, campus_from_path(relative))
        temporary.replace(table)
        print(f'{dataset}: {len(pending):,} additional source files, {count:,} indexed rows', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--feeds', type=Path)
    parser.add_argument('--live', type=Path)
    parser.add_argument('--audits', type=Path)
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--families', nargs='+', default=[*FAMILIES, *SUPPLEMENTAL_FAMILIES,
                                                          'capmetro-rt', 'loggers'])
    parser.add_argument('--datasets', nargs='+', help='Only write these discovered dataset groups')
    parser.add_argument('--reindex', action='store_true', help='Rewrite selected record tables from frozen files')
    parser.add_argument('--reuse', action='store_true', help='Extend the frozen baseline without recopying it')
    args = parser.parse_args()
    if not any((args.feeds, args.live, args.audits)):
        parser.error('Pass --feeds, --live or --audits')
    if args.live:
        snapshot_published(args.output, args.live, args.audits)
    groups = discovered_files(args.feeds, args.audits, args.families)
    if args.datasets:
        groups = {dataset: files for dataset, files in groups.items() if dataset in args.datasets}
    export(args.output, groups, args.reuse, args.reindex)


if __name__ == '__main__':
    main()
