# Look up course requirements in saved catalogs

The course index is an offline research tool for the [source collector](SCRAPER_OPERATIONS.md). It reads the collector's existing SQLite text index with a read-only connection. Keep the resulting database in private research storage. Building a snapshot makes no source requests, changes no queue states and schedules no refreshes.

## Commands

From the repository root, choose a new database filename in an existing private directory. The collector Python environment is sufficient. To select a different collector database, add `--queue /path/to/queue.sqlite` to the build or verification command.

```sh
python3 -B scripts/catalog_index.py "$snapshot" --build
python3 -B scripts/catalog_index.py "$snapshot" --verify
python3 -B scripts/catalog_index.py "$snapshot" --find 'ACC 372T.11'
python3 -B scripts/catalog_index.py "$snapshot" --find 'AERO 201'
(cd scripts && python3 -B -m unittest test_catalog_index test_tamu_courses)
```

Lookup returns every exact match as one JSON object per line. It ignores case and whitespace, preserves dotted topics and exits 1 for no match. Check campus, level, edition and capture date before using a record. A missing row or null field leaves the answer unknown. Confirm current rules with the university before advising a student.

## Read the evidence

- The `sources` table tracks subject pages and exclusions. Only complete, non-archive captures with a matching search document can supply excerpts. The original digest comes from the collector. A separate SHA-256 covers the UTF-8 search text. Offsets are half-open Unicode character positions in that text. Verification replays the parser and checks each saved excerpt, field and lookup key against the indexed document. It cannot authenticate the original HTML.
- Count entries using `courses`. The `evidence` view expands grouped UT codes so every member leads to the same passage. UT pre/corequisites and restrictions cover the entry heading only. Check the full excerpt for topic-specific conditions, recommendations and exceptions. The UT catalog lists several editions together, so the year stays unknown.
- Texas A&M entries retain the first listed code and the original cross-listing in the passage. Read prerequisites in the excerpt. Graduate and undergraduate pages and footer years remain distinct. A matching code alone is insufficient to combine observations.

## December 11, 2026 verification

The November 30–December 1 UTC snapshot produced 11,543 UT entries on 144 subject pages and 9,704 Texas A&M entries on 354 pages. Seven more Texas A&M pages had headings only. Three A&M entries carried a 2025–26 footer. All 21,247 passages were replayed from stored text. No public course or eligibility decisions changed.
