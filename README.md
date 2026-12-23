# Field Guide Data

Two College Station listings advertised $1,015 a month. At Park West that price was per person. At Eastgate it was the starting price for an apartment.

This November 2026 snapshot contains **3,291 rent quotes for ten college towns** and a registry of 1,622 properties. It was frozen on December 11, 2026. These are historical advertisements. Check the listing for current terms and availability.

## Start here

- [Rent quotes with a separate unit column · CSV](data/quote-units.csv)
- [Original quotes with source records · compressed CSV](data/tables/room_quotes.csv.gz)
- [Property names, addresses and guide links · CSV](data/tables/places.csv)
- [Rents advertised now · CSV](https://field-guide-raw-data.sulayman-bowles.workers.dev/v1/prices.csv), updated by the [cloud collector](worker/README.md)
- [Snapshot dates and row counts](data/manifest.json) · [Original public datasets](data/raw/published/)

| Data row | College Station property | Advertised amount | What the amount covers |
| --- | --- | --- | --- |
| 591 | Park West | $1,015 a month | One person |
| 1,249 | Eastgate | From $1,015 a month | One apartment |

The examples illustrate the units. The listings have different terms. Row numbers start at 1 after the header.

## Dates and units

**Leave 290 quotes out of comparisons by unit.** In the original CSV, 128 UT Austin rows have a check date (96) or a floor-plan count (32) in `payer_basis`. Another 159 rows mark the payer as unconfirmed and three leave the field blank.

The companion CSV keeps the original labels and amounts. It leaves `unit` blank in all 290 cases and explains why in `unit_status`. The other labels describe the listed unit only. Confirm dates, fees and payment schedules separately. An installment is not necessarily a month.

## Use the data

Join the files on `campus` and `property_id`. Use `data_row` to look up the full original record. To list per-person quotes without mixing payment periods, run this from the repository root.

```python
import csv
from collections import Counter

with open("data/quote-units.csv", newline="", encoding="utf8") as source:
    periods = Counter(row["payment_period"] for row in csv.DictReader(source)
                      if row["unit"] == "person")
print(periods)
```

Run `python3 scripts/quote_units.py` to reproduce the companion CSV offline. The script reads the original snapshot and makes no network requests.

## Current rents

A small Cloudflare Worker checks about 1,400 official property and university pages, most of them every day or two, and records when an advertised price changes. No person reviews these rents, so open the source page before relying on one. Each row gives its source page and the dates the price was first and last seen. A blank cadence, unit or bedroom count means the page did not state it beside the price. Rows with `several_properties` set to `yes` come from a page that lists more than one property, so they are not credited to any of them.

- One campus: add `?campus=utaustin` to the CSV address
- One property's price history: `/v1/prices?source=<source_id>&history=1`
- Rents tied to each floor plan: the scripts in [`rents/`](rents/README.md) read them from the stored pages

## If you run one of these sites, or want data added

The collector identifies itself as `FieldGuideRawData/1.0` and waits at least a minute between page checks on a site. A page that refuses it is paused after one attempt. The exception is 103 pages that used to work and were refused by December 22, 2026, which are asked again once a month under the same name and stay paused until they answer. To allow the collector, correct a price or have your pages left out, [open an issue](https://github.com/SulaymanB2024/field-guide-data/issues/new). Requests for another campus, property or data field go to the same place.

## Campuses

UT Austin, Texas A&M, Texas Tech, Texas State, UNT, UCF, Purdue West Lafayette, UConn Storrs, UIUC and UCLA.

## Sources and reuse

University publications, property operators and listing services supplied the underlying information. See the original records for source URLs and observation dates. [Data attribution and licensing](DATA_LICENSE.md) covers the compilation and source material. Code is [MIT licensed](LICENSE).

[Collector notes](worker/README.md) describe the running Cloudflare Worker. [Pipeline notes](docs/PIPELINE.md) describe the earlier Mac system, which is retired.
