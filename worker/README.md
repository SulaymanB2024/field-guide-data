# Field Guide raw collector

> **Running on its own since December 22, 2026 CT.** The owner asked for this Worker to resume. It needs no Mac and no agent session. The Mac collectors and agent dispatch retired on December 11 and stay off.

The collector had stopped storing pages on December 8, when it reached its own 250 MB ceiling. The ceiling is now 3.5 GB, pages are kept only when their prices change, and a full page store no longer stops collection.

The scheduled Cloudflare Worker gives the guide network a shared acquisition queue and a dated audit trail. The Worker and its D1 database are named `field-guide-raw-data`. The existing Campus Streams Worker, routes and database operate separately.

## Read the collector

| GET endpoint | Response |
| --- | --- |
| `/v1/status` | Registry, expected cadence, next due time, pause reason, last usable response, UTC-day traffic, and actual cron ticks. Paginate with `limit` and `after`. |
| `/v1/runs` | Immutable attempts, response and capture details, plus the SHA-256 of the retained bytes. Filter by `source` and `mode`, and paginate with `limit` and `before`. |
| `/v1/data` | Downloadable JSON and CSV observations with the same filters. Follow each entry's `download_url`. |
| `/v1/prices` | Advertised rents on each source page, with the dates they were first and last seen. Filter by `campus` or `source`, and paginate with `limit` and `after`. Add `history=1` with a `source` for earlier prices. |
| `/v1/prices.csv` | The same rents, one per row, for every source or one `campus`. |

In `/v1/status`, `collector.is_collecting` is true when the schedule ran within the past hour and a source gave a usable response within the past day. `storage_full` reports whether the page ceiling is reached, and `database_full` whether the D1 ceiling is.

Timestamps in API output are Unix milliseconds UTC. The scheduled handler records separately from manual runs. A `304` run points to the existing body hash. A partial response keeps the exact prefix, content-range if supplied, byte count and outcome. HTTP error bodies, HTML, PDFs, and unreviewed browser/archive bodies stay in authenticated storage. The public data route serves configured machine-readable feeds and factual JSON/CSV imports deliberately marked for publication.

The pinned sources include UT Austin and Texas A&M official housing rates and policies, Texas A&M AggieSearch, AppFolio listing feeds and selected exact units, and university library-hour feeds. The approved bulk registry is generated from existing property identifiers and official source links. Enrollment makes a source eligible for collection. Its own check result shows whether the source responded and usable bytes were kept.

The collector prioritizes American Campus Communities floor-plan lists for The Block, Callaway House, Callaway Villas, Campus Edge on Pierce, and Plaza on University over bulk housing URLs when due. Each list carries the publisher's term and floor-plan attributes, including quoted ranges where supplied. These sources require a complete JSON response with the matching list ID and are kept in authenticated storage. It checks the whole list every six hours by default so it can validate the native structure.

The old Meadowbrook Gardens source pointed to a nursery in New Milford, Connecticut. It was paused in production on November 30. The registry and seed generator use the apartment operator at `www.meadowbrookapt.com`, 120 North Frontage Road, Mansfield Center.

## Price history

`prices.mjs` reads the dollar amounts out of every usable page. One `price_sets` row covers a run of checks that showed the same amounts. A check that finds the same amounts moves `last_seen` forward, and a change closes that row and opens a new one. Rents are read automatically and no person reviews them. Cadence, unit, bedrooms and base or total stay null unless the page stated them beside the amount. Deposits, fees, offers and the surrounding text stay in the private `facts` column.

A page body is kept on the first check, when its amounts change, and when the last kept body is over 60 days old. Configured public feeds keep every distinct body. Other checks record the page's SHA-256 as `body_not_kept sha256:<hash>` in the run's `detail`. On December 23, 2026 page copies grew by about 14.5 MB a day and everything else by about 2.1 MB a day.

A page that prints at least five street addresses and six rents is a manager's list, or a property page that also advertises its neighbours. Those rows, and sources registered for more than one property, have `several_properties` set and no `property_ids`, and some of their rents can be outside the campus area.

Raise `priceParser` when the extraction rules change, so rows show which version read them. A source that answers `304` is not read again, so also clear `etag` and `last_modified` for sources whose current row has the older version.

## Operate the queue

Set `COLLECTOR_ADMIN_TOKEN` in the operator process or use the `Field Guide Raw Collector` item in Mac Keychain. The helper reads that item only for the production collector's HTTPS origin and sends it in the request header. Admin requests require `Authorization: Bearer` with the matching Worker secret. For off-machine use, deploy or rotate the secret via the authenticated Cloudflare account.

```bash
node operator.mjs "$collector_url" register
node operator.mjs "$collector_url" run-now ut-libcal
node operator.mjs "$collector_url" pause ut-libcal
node operator.mjs "$collector_url" interval ut-libcal 720
node operator.mjs "$collector_url" resume ut-libcal
node operator.mjs "$collector_url" backfill ut-bent-tree-unit-1 20240209172912
```

`register` accepts optional campus names or exact approved source IDs. `POST /v1/admin/register` accepts 1–100 approved registry objects per request and preserves the schedule of sources already enrolled. `run-now` checks an explicit source, including one paused for cron, subject to pacing and budget. `backfill` queues an exact Wayback timestamp and checks the archive redirect against the source URL. `GET /v1/admin/run/<id>` returns the full metadata and redirect chain. `GET /v1/admin/capture/<id>` returns stored bytes.

Import a captured file without touching the origin again. Use its original observation timestamp. `import-manifest` accepts an array of up to 100 entries, each with `file`, `media_type`, `source`, `method`, `observed_at`, and optional `evidence_url`, `archive_time`, `http_status`, `complete`, or `publish`. Supported methods are `browser`, `wayback`, `common_crawl`, `manual_http`, and `factual_export`. Use `publish: "facts"` for complete factual JSON/CSV reviewed for public release. Browser rendering and Common Crawl lookup run separately and import via this format.

```bash
node operator.mjs "$collector_url" import ut-bent-tree-unit-1 observed.html browser 2024-02-09T17:29:12Z text/html
node operator.mjs "$collector_url" import-manifest captures.json
```

The five-minute cron checks up to six due sources and reserves capacity for the pinned feeds. A source's check interval can range from 15 minutes to 30 days. The oldest due sources receive the available slots, with one initial fetch per hostname per tick and one minute of spacing per hostname across invocations. The collector honors Retry-After and pauses a source that returns a challenge or access denial, including a 406, since every request accepts any format. `refusal_retry_days` is the exception: a source refused with `access_denied` is asked again after that many days, resumes if it answers and otherwise stays paused until the next try. The owner approved 30 days for 103 sources that used to work (migration `0005`), and a source refused after December 22, 2026 does not get it automatically. `pause` stops the retries. A source that keeps failing for other reasons is asked less and less often, down to once a week. The default UTC-day ceilings are 1,200 origin requests and 128 MB of captured bytes. Redirect hops count toward the daily ceiling and a 12-request limit per tick. Authorized operators can change daily request and byte ceilings and the number of sources per tick within the configured bounds, for example `node operator.mjs "$collector_url" budgets origin_requests_per_day=1000 captured_bytes_per_day=96000000 sources_per_tick=5`. Individual captures keep up to 1.5 MB. Up to 3.5 GB of compressed pages are kept. At that ceiling the collector stops keeping pages and carries on checking prices. Identical captures reuse one stored body. Large enrollment waves can take multiple days to reach their first check.

## Fit on Cloudflare's free plan

The free plan gives a scheduled run 10 ms of CPU and 50 outside requests, a D1 database 500 MB, and an account 5 GB of Durable Object storage. A run here uses about 43 ms, so `index.mjs` hands every request and scheduled run to one Durable Object, `Collector`, which is allowed 30 seconds. `worker.mjs` runs inside it.

Page copies are the bulk of the data. They live in four `PageStore` objects, chosen by the first digit of the page's SHA-256, and D1 keeps only each page's hash and size. All checks stop when D1 reaches 450 MB, because at 500 MB D1 refuses every write. A tick makes at most 12 outside requests and 40 D1 calls; the tests check both.

`GET /v1/admin/page/<sha256>` returns one stored page. To save many, pipe their hashes to the helper:

```bash
node operator.mjs "$collector_url" page-copies folder < hashes.txt
```

## Release and validate

Use the authenticated, pinned Wrangler CLI from the established Field Guide Cloudflare toolchain, currently 4.164.0. Set `wrangler_bin` to its executable and run these from this directory. Set the shell proxy variables when the operating environment requires them. The companion config pins its own name, account, D1 binding and Durable Objects.

```bash
node --test worker.test.mjs
"$wrangler_bin" deploy --config wrangler.jsonc --dry-run --no-autoconfig
"$wrangler_bin" d1 execute RAW --config wrangler.jsonc --remote --file schema.sql
"$wrangler_bin" deploy --config wrangler.jsonc --no-autoconfig
"$wrangler_bin" secret put COLLECTOR_ADMIN_TOKEN --config wrangler.jsonc
```

The schema command is for initial provisioning. Later schema changes are in `migrations/`; run each new file once with the same `d1 execute` command, before deploying the code that needs it. Check the live status plus a run with mode `scheduled` after the cron fires. Check that anonymous admin access returns `401` and that a public data download matches its SHA-256.
