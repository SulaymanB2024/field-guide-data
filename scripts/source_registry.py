#!/usr/bin/env python3
"""Build recurring crawler seeds from the existing property/source registries."""
import argparse
import csv
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

CAMPUSES = ['utaustin', 'collegestation', 'lubbock', 'sanmarcos', 'denton',
            'orlando', 'westlafayette', 'storrs', 'urbanachampaign', 'westwood']
NON_DATA = re.compile(r'(?:^|/)(?:contact_us_form|apply|application|login|log-in|sign-in|signin|account|register|resident-portal)(?:/|$)', re.I)
# The older Storrs seed names a New Milford nursery. The apartment operator's
# published address is 120 North Frontage Road, Mansfield Center, Connecticut.
SOURCE_URL_CORRECTIONS = {
    ('storrs', 'meadowbrook-gardens', 'https://www.meadowbrookgardens.com/'):
        'https://www.meadowbrookapt.com/',
}

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--feeds', type=Path, required=True)
    ap.add_argument('--ut-inventory', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    args = ap.parse_args()
    sources = {}

    def add(url, campus, pid):
        if not isinstance(url, str):
            return
        url = SOURCE_URL_CORRECTIONS.get((campus, str(pid), url.strip()), url)
        try:
            parsed = urlsplit(url.strip())
        except ValueError:
            return
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
            return
        if NON_DATA.search(parsed.path) or 'mailto:' in url:
            return
        clean = urlunsplit((parsed.scheme, parsed.netloc.lower(), parsed.path or '/', parsed.query, ''))
        if clean not in sources:
            frequency = 360 if re.search(r'floor.?plan|rates|availability|listings|monthly-cost', parsed.path, re.I) else 1440
            sources[clean] = dict(id='housing-' + hashlib.sha256(clean.encode()).hexdigest()[:20],
                                 campus=campus, family='housing', publisher=parsed.hostname,
                                 url=clean, minutes=frequency, property_ids=[], campuses=[])
        item = sources[clean]
        entity = campus + ':' + str(pid)
        if entity not in item['property_ids']:
            item['property_ids'].append(entity)
        if campus not in item['campuses']:
            item['campuses'].append(campus)

    for campus in CAMPUSES:
        family = 'ut_housing_facts' if campus == 'utaustin' else 'housing_facts'
        path = args.feeds / family / (campus + '.json')
        if not path.exists():
            continue
        data = json.loads(path.read_text())
        for prop in data.get('records', []):
            for url in prop.get('official_urls', []):
                add(url, campus, prop['id'])
    with args.ut_inventory.open(newline='') as f:
        for prop in csv.DictReader(f):
            value = prop.get('source_urls', '')
            try:
                urls = json.loads(value)
            except (ValueError, TypeError):
                urls = re.findall(r'https://[^\s|;<>"\]]+', value)
            if isinstance(urls, str):
                urls = [urls]
            for url in urls:
                add(url, 'utaustin', prop['property_id'])
    rows = [sources[url] for url in sorted(sources)]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(rows, indent=2) + '\n')
    print(json.dumps(dict(sources=len(rows), origins=len(set(r['publisher'] for r in rows)),
                          campus_sources={c: sum(c in r['campuses'] for r in rows) for c in CAMPUSES})))

if __name__ == '__main__':
    main()
