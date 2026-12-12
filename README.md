# Field Guide Data

> **Collection retired · December 11, 2026 CT.** The Mac collectors and agent dispatch have stopped. The raw collector schedule is disabled in this revision. Keep the queue, holds, published data and private snapshots intact. The operating instructions below document the former setup. Do not reinstall or restart without a new owner decision.

Open research data about housing, academic choices, costs and campus services at ten university communities.

This repository contains collection tools, schemas and selected datasets already published by the Field Guide network. Detailed raw research, unpublished joins and photo archives are maintained in a private research warehouse.

The public snapshot contains the published housing registry and room quotes. Full research snapshots, including historical and current structured observations and native campus datasets, are distributed through releases in the private research warehouse.

## Worker activity

The [worker feed](docs/terminal-feed/README.md) shows a live terminal view of Codex teams, Claude sessions, collector progress and written updates. Run `scraper-feed` after installation, or `python3 scripts/scraper_feed.py --once` for a snapshot. It reads local status only and leaves the workers running independently.

The [scraper supervisor](docs/SCRAPER_OPERATIONS.md) automatically extracts retained source records, caches unchanged parser results and assigns grouped format problems to leased agents. The local dashboard shows both downloading and structured-data progress.

December 2 deployment: the existing Mac service now owns acquisition, extraction and agent dispatch. Its first working increment passed 37,800 source rows, including 5,867 official IPEDS cost entities with all 418 source columns. Project QA, real Start/Stop cleanup and 390/1440 dashboard checks passed. A matched fee-table job used 13,048 total tokens versus 26,423 before and returned the same 13 verified rows. Formats requiring new code remain in the engineering queue; their retained source examples define the next adapters.

The [American Campus replay](docs/SCRAPER_OPERATIONS.md#american-campus-source-replay) recovers dated plan inventories and layout terms from verified local captures. Private records retain publisher fee flags, availability and payment labels.

## Campuses

UT Austin, Texas A&M, Texas Tech, Texas State, UNT, UCF, Purdue West Lafayette, UConn Storrs, UIUC and UCLA.

## Start here

- [Property registry](data/tables/places.csv): published housing identities, addresses, guide links and finder membership.
- [Room and price observations](data/tables/room_quotes.csv.gz): the published finder room rows, with the original record retained.
- [Raw published datasets](data/raw/published/): source JSON and release information by campus.
- [Release manifest](data/manifest.json): snapshot dates, files, dataset sizes and row counts.

Dataset families include rental prices and history, fees, lease terms, housing eligibility, ownership, inspections, permits, mapped travel, grade distributions, sections, catalogs, degree requirements, transfer, tuition, outcomes and campus services. Detailed collections remain private until selected for publication; the public manifest describes only the selected public snapshot.

## Use the data

CSV files ending in `.gz` can be opened with Python, R, DuckDB or another gzip-aware reader:

```python
import pandas as pd

places = pd.read_csv('data/tables/places.csv')
quotes = pd.read_csv('data/tables/room_quotes.csv.gz')
print(places.groupby('campus').size())
```

Each indexed source table has the same outer columns: dataset, campus, source file, row number, record ID, entity ID, observation time, source URL and the original JSON record. Fields inside the JSON preserve the source's schema. [Schema notes](docs/SCHEMA.md) describe the tables and identifiers.

For an authorized research snapshot, decompress `field-guide.sqlite.gz` with `gunzip` and open it with SQLite. Use `places` and `room_quotes` for published housing, `records` for indexed source rows, and `source_files` for the raw file inventory. The full database is currently private; the collection and reader code here is public.

```sql
SELECT name, address, url
FROM places
WHERE campus = 'utaustin';

SELECT dataset, campus, COUNT(*) AS rows
FROM records
GROUP BY dataset, campus;
```

Use the Python reader to query original record fields. It opens the release database read-only and exposes full JSON through `record_payloads`.

```sh
python3 scripts/read_database.py field-guide.sqlite \
  "SELECT entity_id, json_extract(record_json, '$.rent') AS rent, observed_at
   FROM record_payloads WHERE dataset = 'ut_exact_units' LIMIT 10"
```

## Dates and units

Source capture time, printed effective date, academic/lease term and export time have different fields. A newly exported historical observation retains its historical date. Prices retain their original person, room or apartment basis and payment cadence. Nulls are kept as nulls. Repeated observations are useful for history; they are not separate mandatory charges.

The raw data does not require a complete lease, resolved conflict or website comparison label. Campus-specific inputs and supplements can have different coverage from the public finder.

## Collection and reproducibility

[Pipeline notes](docs/PIPELINE.md) describe raw capture, normalization, the private warehouse and research tables. [The shared network guard](scripts/network_guard.py) serializes local collection and bounded uploads, pauses on proxy capacity or host load, and retains a shared cooldown after transport errors.

[`scripts/export.py`](scripts/export.py) snapshots structured collector feeds and published guide assets and writes the raw files and CSV tables. [`scripts/build_database.py`](scripts/build_database.py) builds SQLite and the manifest from that snapshot. [`scripts/package_release.py`](scripts/package_release.py) assembles the downloads. See each command's `--help` for input roots and options.

Sources include university publications, property operators and public listing systems, municipal/county data, federal datasets and historical web captures. Individual records and source manifests retain URLs, capture dates and source-specific attribution.

Code is MIT licensed. [Data attribution and licensing](DATA_LICENSE.md) covers the original Field Guide compilation and source-specific material.


## Collection update · November 30, 2026

Public page collectors can request an exact `Accept: text/html` representation through `bounded_http.fetch(url, headers={"Accept": "text/html"})`. This exposes complete HTML on publishers that otherwise return a stripped JSON fragment. The existing source admission, byte limits, deadlines and TLS checks still apply. The HTTP reader passed 22 offline tests and the HTML header contract passed three additional tests.

## Local collection deadlines

A local job budget that expires before a source connection raises a typed acquisition deadline. The request guard keeps that event separate from a proxy outage and releases the unused source-pacing slot. Real proxy timeouts still use the existing failure circuit. Run `python3 -B -m unittest test_network_guard test_bounded_http test_admission_deadline` from `scripts/` for the 43 focused transport checks.
