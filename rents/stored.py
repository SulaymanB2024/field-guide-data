"""Helpers shared by the rent scripts."""
import datetime, json
from pathlib import Path

REGISTRY = Path(__file__).resolve().parent.parent / 'worker' / 'approved-housing-sources.json'

def registry():
    data = json.loads(REGISTRY.read_text())
    return {row['id']: row for row in data}

def central_day(ms):
    from zoneinfo import ZoneInfo
    return datetime.datetime.fromtimestamp(ms / 1000, ZoneInfo('America/Chicago')).strftime('%Y-%m-%d')
