# Field Guide Data

Open research data about housing, academic choices, costs and campus services at ten university communities.

This repository combines Field Guide's published datasets, retained source observations and new collections. Raw structured records remain available alongside the indexed tables, including incomplete observations and multiple observations of the same property or course.

The initial public cut contains the published housing registry and room quotes. Historical and academic collection snapshots are being added in subsequent data commits during the November 29–30 research run.

## Campuses

UT Austin, Texas A&M, Texas Tech, Texas State, UNT, UCF, Purdue West Lafayette, UConn Storrs, UIUC and UCLA.

## Start here

- [Property registry](data/tables/places.csv): published housing identities, addresses, guide links and finder membership.
- [Room and price observations](data/tables/room_quotes.csv.gz): the published finder room rows, with the original record retained.
- [Raw published datasets](data/raw/published/): source JSON and release information by campus.
- [Collected datasets](data/raw/collected/): compressed source-structured JSON, JSONL and tables, grouped by dataset family.
- [Record tables](data/tables/): compressed CSV indexes retaining the full source record in `record_json`.
- [Release manifest](data/manifest.json): snapshot dates, files, dataset sizes and row counts.
- [Downloadable releases](https://github.com/SulaymanB2024/field-guide-data/releases): complete data package and SQLite database.

Dataset families include rental prices and history, fees, lease terms, housing eligibility, ownership, inspections, permits, mapped travel, grade distributions, sections, catalogs, degree requirements, transfer, tuition, outcomes and campus services. The manifest identifies the families included in each release.

## Use the data

CSV files ending in `.gz` can be opened with Python, R, DuckDB or another gzip-aware reader:

```python
import pandas as pd

places = pd.read_csv('data/tables/places.csv')
quotes = pd.read_csv('data/tables/room_quotes.csv.gz')
print(places.groupby('campus').size())
```

Each indexed source table has the same outer columns: dataset, campus, source file, row number, record ID, entity ID, observation time, source URL and the original JSON record. Fields inside the JSON preserve the source's schema. [Schema notes](docs/SCHEMA.md) describe the tables and identifiers.

The SQLite release supports ordinary SQL and SQLite JSON functions. The database contains `places`, `room_quotes`, `records` and `source_files`. For example:

```sql
SELECT name, address, url
FROM places
WHERE campus = 'utaustin';

SELECT dataset, campus, COUNT(*) AS rows
FROM records
GROUP BY dataset, campus;
```

## Dates and units

Source capture time, printed effective date, academic/lease term and export time have different fields. A newly exported historical observation retains its historical date. Prices retain their original person, room or apartment basis and payment cadence. Nulls are kept as nulls. Repeated observations are useful for history; they are not separate mandatory charges.

The raw data does not require a complete lease, resolved conflict or website comparison label. Campus-specific inputs and supplements can have different coverage from the public finder.

## Collection and reproducibility

[`scripts/export.py`](scripts/export.py) snapshots structured collector feeds and published guide assets, writes the raw files and generates the record tables/database. Input roots are command-line arguments; credentials and private analytics are not inputs to the public dataset.

Sources include university publications, property operators and public listing systems, municipal/county data, federal datasets and historical web captures. Individual records and source manifests retain URLs, capture dates and source-specific attribution.

Code is MIT licensed. [Data attribution and licensing](DATA_LICENSE.md) covers the original Field Guide compilation and source-specific material.

