"""American Campus source-native inventory and layout observations. No price inference."""
import hashlib
import json
import math
from pathlib import Path
import re

VERSION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:20]
PREFIX = 'https://www.americancampus.com/api/lightning/'
_GUID = r'[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}'
_ENDPOINT = re.compile(re.escape(PREFIX) + rf'(?:floorplans/([0-9]+)|floorplandetails/({_GUID})/({_GUID}))')


def acc_url(url):
    return bool(_ENDPOINT.fullmatch(url))


def _unique(pairs):
    item = dict(pairs)
    if len(item) != len(pairs):
        raise ValueError('Duplicate ACC source key')
    return item


def _text(item, key):
    value = item.get(key) if isinstance(item, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'Missing ACC {key}')
    return value


def _items(item, key):
    rows = item.get(key)
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise ValueError(f'Invalid ACC {key}')
    return enumerate(rows)


def _reject(value):
    raise ValueError('Nonfinite ACC value')


def acc_records(raw, url):
    match = _ENDPOINT.fullmatch(url)
    if not match:
        raise ValueError('Unknown ACC endpoint')
    source = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique, parse_constant=_reject)
    if not isinstance(source, dict):
        raise ValueError('ACC object required')
    listing, plan, term = match.groups()
    rows = []
    seen = set()
    if listing is not None:
        if source.get('FloorplanListID') != listing:
            raise ValueError('ACC list identity mismatch')
        for i, group in _items(source, 'Terms'):
            term = _text(group, 'ID')
            label = _text(group, 'Text')
            for j, item in _items(group, 'Attributes'):
                plan = _text(item, 'FloorplanID')
                detail = f'/api/lightning/floorplandetails/{plan}/{term}'
                if (item.get('DetailUrl') != detail or not acc_url('https://www.americancampus.com' + detail)
                        or (plan, term) in seen):
                    raise ValueError('ACC inventory link or identity mismatch')
                seen.add((plan, term))
                rows.append(dict(record_type='acc_inventory', source_pointer=f'/Terms/{i}/Attributes/{j}',
                                 list_id=listing, term_id=term, term_name=label, floorplan_id=plan,
                                 footer=source.get('FooterText'), raw_record=item))
        return rows

    if source.get('FloorplanID') != plan or source.get('TermID') != term:
        raise ValueError('ACC plan or term identity mismatch')
    label = _text(source, 'TermName')
    for i, item in _items(source, 'Layouts'):
        layout = _text(item, 'ID')
        if layout in seen:
            raise ValueError('Duplicate ACC layout')
        seen.add(layout)
        for key in ('Price', 'AdjustedPrice'):
            value = item.get(key)
            if type(value) not in (float, int) or not math.isfinite(value):
                raise ValueError(f'Invalid ACC {key}')
        _text(item, 'PricingText')
        _text(item, 'Title')
        if type(item.get('Available')) is not bool or not isinstance(item.get('ApplicationDetail'), list):
            raise ValueError('Invalid ACC availability or application detail')
        rows.append(dict(record_type='acc_layout', source_pointer=f'/Layouts/{i}', floorplan_id=plan,
                         term_id=term, term_name=label, layout_id=layout, footer=source.get('FooterText'),
                         floorplan_title=source.get('Title'), sqft=source.get('Sqft'), raw_record=item))
    return rows
