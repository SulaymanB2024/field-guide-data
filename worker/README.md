# Field Guide raw collector

> **Collection retired · December 11, 2026 CT.** The Mac collectors and agent dispatch have stopped. The raw collector schedule is disabled in this revision. Keep the queue, holds, published data and private snapshots intact. The operating instructions below document the former setup. Do not reinstall or restart without a new owner decision.

The native-list priority update remains unreleased. Changing the collection schedule leaves the deployed code, database and read routes intact.

The scheduled Cloudflare Worker gives the guide network a shared acquisition queue and a dated audit trail. The Worker and its D1 database are named `field-guide-raw-data`. The existing Campus Streams Worker, routes and database operate separately.

## Read the collector

| GET endpoint | Response |
| --- | --- |
| `/v1/status` | Registry, expected cadence, next due time, pause reason, last usable response, UTC-day traffic, and actual cron ticks. Paginate with `limit` and `after`. |
| `/v1/runs` | Immutable attempts, response and capture details, plus the SHA-256 of the retained bytes. Filter by `source` and `mode`, and paginate with `limit` and `before`. |
| `/v1/data` | Downloadable JSON and CSV observations with the same filters. Follow each entry's `download_url`. |

Timestamps in API output are Unix milliseconds UTC. The scheduled handler records separately from manual runs. A `304` run points to the existing body hash. A partial response keeps the exact prefix, content-range if supplied, byte count and outcome. HTTP error bodies, HTML, PDFs, and unreviewed browser/archive bodies stay in authenticated storage. The public data route serves configured machine-readable feeds and factual JSON/CSV imports deliberately marked for publication.

The pinned sources include UT Austin and Texas A&M official housing rates and policies, Texas A&M AggieSearch, AppFolio listing feeds and selected exact units, and university library-hour feeds. The approved bulk registry is generated from existing property identifiers and official source links. Enrollment makes a source eligible for collection. Its own check result shows whether the source responded and usable bytes were kept.

The prepared update prioritizes American Campus Communities floor-plan lists for The Block, Callaway House, Callaway Villas, Campus Edge on Pierce, and Plaza on University over bulk housing URLs when due. Each list carries the publisher's term and floor-plan attributes, including quoted ranges where supplied. These sources require a complete JSON response with the matching list ID and are kept in authenticated storage. The update checks the whole list every six hours by default so it can validate the native structure, and stores each distinct body only once.

The old Meadowbrook Gardens source pointed to a nursery in New Milford, Connecticut. It was paused in production on November 30. The prepared registry and seed generator use the apartment operator at `www.meadowbrookapt.com`, 120 North Frontage Road, Mansfield Center. The replacement becomes eligible after the registry update is deployed and enrolled.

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

The five-minute cron checks up to six due sources and reserves capacity for the pinned feeds. A source's check interval can range from 15 minutes to 30 days. The oldest due sources receive the available slots, with one initial fetch per hostname per tick and one minute of spacing per hostname across invocations. The collector honors Retry-After and pauses a source that returns a challenge or access denial. The default UTC-day ceilings are 1,200 origin requests and 128 MB of captured bytes. Redirect hops count toward the daily ceiling and a 12-request limit per tick. Authorized operators can change daily request and byte ceilings and the number of sources per tick within the configured bounds, for example `node operator.mjs "$collector_url" budgets origin_requests_per_day=1000 captured_bytes_per_day=96000000 sources_per_tick=5`. Individual captures keep up to 1.5 MB. The database stops acquiring new bodies at a 250 MB compressed-body ceiling. Identical captures reuse one stored body. Large enrollment waves can take multiple days to reach their first check.

## Release and validate

Use the authenticated, pinned Wrangler CLI from the established Field Guide Cloudflare toolchain, currently 4.164.0. Set `wrangler_bin` to its executable and run these from this directory. Set the shell proxy variables when the operating environment requires them. The companion config pins its own name, account and D1 binding.

```bash
node --test worker.test.mjs
"$wrangler_bin" deploy --config wrangler.jsonc --dry-run --no-autoconfig
"$wrangler_bin" d1 execute RAW --config wrangler.jsonc --remote --file schema.sql
"$wrangler_bin" deploy --config wrangler.jsonc --no-autoconfig
"$wrangler_bin" secret put COLLECTOR_ADMIN_TOKEN --config wrangler.jsonc
```

The schema command is for initial provisioning. Subsequent schema changes should use a versioned migration. Check the live status plus a run with mode `scheduled` after the cron fires. Check that anonymous admin access returns `401` and that a public data download matches its SHA-256.
