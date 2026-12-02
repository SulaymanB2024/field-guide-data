"""Replay exact, observed official IPEDS cost archives into source-native rows."""
import csv
import io
import re
from urllib.parse import urlsplit
import zipfile


def ipeds_cost_url(url):
    parsed = urlsplit(url)
    return (parsed.scheme == 'https' and parsed.hostname == 'nces.ed.gov'
            and re.fullmatch(r'/ipeds/complete-data-files/COST1_\d{4}\.zip', parsed.path) is not None)


def ipeds_cost(raw, url):
    if not ipeds_cost_url(url):
        raise ValueError('Not a registered official IPEDS cost source')
    year = int(re.search(r'COST1_(\d{4})\.zip$', urlsplit(url).path)[1])
    member = f'cost1_{year}.csv'
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        matches = [item for item in archive.infolist() if item.filename.lower() == member]
        if len(matches) != 1 or matches[0].file_size > 64 * 1024 * 1024:
            raise ValueError('Missing or oversized expected IPEDS member')
        with archive.open(matches[0]) as source:
            body = source.read(64 * 1024 * 1024 + 1)
    if len(body) > 64 * 1024 * 1024:
        raise ValueError('IPEDS member exceeds replay limit')
    try:
        text = body.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = body.decode('cp1252')
    reader = csv.DictReader(io.StringIO(text, newline=''))
    headers = reader.fieldnames or []
    if 'UNITID' not in headers or len(headers) != len(set(headers)):
        raise ValueError('IPEDS identity column or unique headers missing')
    result, seen = [], set()
    for number, item in enumerate(reader, 2):
        unit = item.get('UNITID')
        if not unit or unit in seen or None in item or any(value is None for value in item.values()):
            raise ValueError('IPEDS row identity, width or uniqueness changed')
        seen.add(unit)
        result.append({'record_type': 'ipeds_cost_row',
                       'source_pointer': f'zip:{member}/csv-row/{number}',
                       'component': 'COST1', 'collection_year': year,
                       'unitid': unit, 'raw_record': item})
    if not result:
        raise ValueError('Empty IPEDS source')
    return result
