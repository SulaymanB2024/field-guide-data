# Data schema

## Property registry

`places.csv` and SQLite `places` use `(campus, property_id)` as their key. `in_finder` identifies membership in the published finder. Supplemental published property directories and campus housing are included even when absent from that finder. `record_json` preserves the source record.

Campus IDs are `utaustin`, `collegestation`, `lubbock`, `sanmarcos`, `denton`, `orlando`, `westlafayette`, `storrs`, `urbanachampaign` and `westwood`.

Names and addresses can change. Different upstream IDs are retained; a shared name or address alone does not merge two residences.

## Room quotes

`room_quotes.csv.gz` and SQLite `room_quotes` contain every room row from the published finder payloads. Columns are campus, property ID, quote ID, amount, payer basis, payment period, payment count, lease dates, checked-at, source URL and original JSON.

An installment amount is retained as an installment. A monthly estimate or normalized comparison value in the original record remains distinct from the printed amount. Room type, availability, year and supplementary evidence remain in `record_json`.

## Collected records

The dataset-family CSVs and SQLite `records` share the source and identity fields below. CSVs and the Python reader’s `record_payloads` view expose the payload as `record_json`.

| Column | Meaning |
|---|---|
| dataset | Collector/feed family |
| campus | Source campus key, where present |
| source_file | Relative path to the preserved raw file |
| row_number | One-based row of the source record projection |
| record_id | Original observation/row identifier, where present |
| entity_id | Original property/building/course identifier, where present |
| observed_at | Original observation/capture/check time, where directly available |
| source_url | Original source URL, where directly available |
| record_json | Full source-structured record |

`(source_file, row_number)` is unique. Nested arrays usually remain with their parent record. The A&M academic section files project sections and carry their term keys. The A&M course-description and prerequisite maps project one record per course. A row count describes indexed source records. Multiple sources and dates can describe the same apartment or course.

SQLite stores matching record payloads as zlib-compressed UTF-8 JSONL blocks. The `record_index` table links each `(file_id, row_number)` to its block. `record_blocks.first_row` identifies the first row in a block, so its zero-based JSONL offset is `row_number - first_row`. [`scripts/read_database.py`](../scripts/read_database.py) provides the SQLite `record_payloads` view without extensions. Both the citywide Austin permit corpus and property-linked civic sources are indexed.

A zero `source_files.row_count` means the source is carried without a row projection. Examples include alternate encodings, metadata, empty arrays, original transit protobufs, and native GTFS ZIP files. The raw archive includes these files.

## Raw files and snapshots

Files under `data/raw/collected/<family>/` preserve the source schema, including declared split parts. A small root JSON can point to multiple JSONL parts; read those declarations when loading a feed. JSON and CSV sources are gzip-compressed for transport. Existing gzip parts keep their original compression.

`data/manifest.json` records the packaging time, source generation time for published releases where provided, row counts and compressed sizes. Published guide snapshots carry their public release metadata. A capture date can differ from the date the university or operator reported. The November 2026 archive preserves public structured data and its source references. The raw archive also carries publisher GTFS ZIPs and CapMetro wire-format protobuf captures. Embedded credentials and signed parameters are redacted where discovered. One Storrs course note retains its course row with an excluded ratings link removed. The manifest names affected files.

UT Austin’s acquisition contains its consistent batch of properties, sources and observations, and a separate exact-unit dataset. Use left joins from `observations.jsonl.gz` on `property_id` and `source_id` to the corresponding property and source files. In the frozen batch, 46 observations have no source ID, one has no property ID, and 2,825 refer to 92 collector property IDs outside the 844-row property file. Texas A&M’s primary-source housing snapshot, published-local baseline and native academic datasets have distinct dataset families. See the acquisition indexes and summaries for their input coverage.

## Attribution

Source and license metadata remain in raw records/manifests. OpenStreetMap-derived material retains OpenStreetMap attribution and ODbL references. Government, university, operator and archive observations retain their respective source identities.

