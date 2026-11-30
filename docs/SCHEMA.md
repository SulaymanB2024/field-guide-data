# Data schema

## Property registry

`places.csv` and SQLite `places` use `(campus, property_id)` as their key. `in_finder` identifies membership in the published finder. Supplemental published property directories and campus housing are included even when absent from that finder. `record_json` preserves the source record.

Campus IDs are `utaustin`, `collegestation`, `lubbock`, `sanmarcos`, `denton`, `orlando`, `westlafayette`, `storrs`, `urbanachampaign` and `westwood`.

Names and addresses can change. Different upstream IDs are retained; a shared name or address alone does not merge two residences.

## Room quotes

`room_quotes.csv.gz` and SQLite `room_quotes` contain every room row from the published finder payloads. Columns are campus, property ID, quote ID, amount, payer basis, payment period, payment count, lease dates, checked-at, source URL and original JSON.

An installment amount is retained as an installment. A monthly estimate or normalized comparison value in the original record remains distinct from the printed amount. Room type, availability, year and supplementary evidence remain in `record_json`.

## Collected records

Every dataset-family CSV and SQLite `records` share:

| Column | Meaning |
|---|---|
| dataset | Collector/feed family |
| campus | Source campus key, where present |
| source_file | Relative path to the preserved raw file |
| row_number | One-based row within that raw file's primary record array or JSONL/CSV |
| record_id | Original observation/row identifier, where present |
| entity_id | Original property/building/course identifier, where present |
| observed_at | Original observation/capture/check time, where directly available |
| source_url | Original source URL, where directly available |
| record_json | Full source-structured record |

`(source_file, row_number)` is unique. Nested arrays are retained inside their parent record. A row count therefore describes indexed source records, not a count of independent facts, apartments or students.

The citywide Austin permit corpus is complete in the raw files and its CSV. It is omitted from the portable SQLite record table to avoid duplicating several gigabytes of citywide background data; property-linked civic records remain indexed. The manifest lists these raw-only families.

## Raw files and snapshots

Files under `data/raw/collected/<family>/` preserve the source schema, including declared split parts. A small root JSON can point to multiple JSONL parts; read those declarations when loading a feed. JSON and CSV sources are gzip-compressed for transport. Existing gzip parts keep their original compression.

`data/manifest.json` records export time, each file's source generation time where available, row counts and sizes. Published guide snapshots also retain their public release metadata. An interrupted or replaced input is reported instead of silently mixing that file's bytes.

## Attribution

Source and license metadata remain in raw records/manifests. OpenStreetMap-derived material retains OpenStreetMap attribution and ODbL references. Government, university, operator and archive observations retain their respective source identities.

