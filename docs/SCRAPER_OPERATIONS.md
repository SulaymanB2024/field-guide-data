# Autonomous source pipeline

> **Historical documentation.** The Mac collectors and agent dispatch ended December 11, 2026, and the commands below describe that retired system. Collection now runs in the separate [Cloudflare Worker](../worker/README.md). Do not install or restart it. Use the [published snapshot](../README.md#start-here) for analysis.

The existing Mac service now runs the downloader and extraction supervisor together. Open [Worker Feed](http://127.0.0.1:8395) for queue progress, structured rows, source refresh contracts and agent decisions. Start and Stop control the combined service.

```mermaid
flowchart LR
    Q[Useful source queue] --> F[Guarded fetch and saved original]
    F --> I[Search index]
    I --> P[Source parser and version cache]
    P --> W[Structured source warehouse]
    P --> E[Grouped format problems]
    E --> A[Leased source engineer agent]
    A --> V[Validate against saved source]
    V --> P
    W --> R[Source refresh contracts]
    R --> Q
```

The downloader retains originals and indexes documents. The supervisor reads those saved files, verifies their decoded SHA, and extracts source-native records into `autonomous/pipeline.sqlite`. It never makes a source request. Known leasing adapters and official IPEDS cost archives run as ordinary code. A source URL, body hash and parser version identify an extraction; repeated captures reuse it and retain their separate observation clocks.

Query `source_records` in `pipeline.sqlite` for records joined to source URLs, capture/archive dates, retained files, source hashes, campus metadata and parser versions. Values, missing-value codes, payer basis and payment cadence keep their published representation. Raw source staging and website admission remain separate. IPEDS collection year is a field on each record; a 2024 collection captured in 2026 does not become 2026 tuition.

## Agents manage exceptions

One source-engineer role handles grouped source-format problems. It receives an evidence brief of at most 8 KB, uses the existing ChatGPT subscription through Codex CLI, and returns a fixed JSON decision. It can register a table parser, defer irrelevant material, or identify a case needing a code adapter. It does not receive arbitrary source commands or publication authority. App/plugin, shell, browser, memory and delegation features are disabled for this classifier job.

The classifier uses a compact role instruction file and a minimal skills catalog; project and operator policies stay in force. Deterministic compatibility checks route unsupported tables directly to code work. A repair wakes only the captures linked to that exact problem group. [Codex configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference) documents the instruction-file and skills-context settings.

Before a parser is admitted, the controller checks the live lease, exact observed URL, source bytes, published headers, selector and row widths. Parser installation and the job decision commit together. A reviewed shape can be reused on the same publisher only after the same source checks pass for each URL. Merged cells and nested tables require a specific adapter rather than guessed columns.

Only one agent job runs at a time. Duplicate problems share one job; routine successes and an empty queue make no model calls. Jobs have leases, a four-minute deadline and two attempts. Auth and subscription quota failures pause agent dispatch while deterministic extraction continues. New code adapters need focused tests, a Git commit and a service restart; loaded code and its version hash stay paired until then. Complex code work remains visible in the repair backlog.

Offer contracts revisit after 24 hours, fee contracts after seven days, academic tables after 30 days and fixed annual IPEDS cost editions after a year. The scheduler requeues only completed, currently useful, unheld sources. It cannot release access holds or unfinished retries. Wayback captures keep the archive clock and never become current refresh candidates.

Generic university navigation beyond one discovery hop goes to scope review. Generated calendar dates, duplicated feeds, faceted historical-library navigation, login, fundraising and subscription pages do not create a new crawl frontier. Explicit academic and historical dataset sources retain their scope. Registered source ownership survives rediscovery.

## Operate it

Use the collector virtualenv Python with `scripts/scraper_service.py`:

| Action | Effect |
|---|---|
| `status` | Read actual service PIDs, acquisition and extraction status |
| `resume` | Start the existing combined service with its persistent queue |
| `pause` | Pause acquisition and extraction between bounded jobs |
| `stop` | Persist pause, unload the service and reap its child processes |
| `agents-pause` | Pause new model jobs while ordinary extraction continues |
| `agents-resume` | Permit new model jobs, respecting provider backoff |
| `qa` | Run the focused acquisition tests |

The existing service owns both stages; no second recurring LaunchAgent is installed. Local request and download quotas remain unlimited. Source admission, protected transport, provider quotas, host holds and the existing 5 GiB storage reserve remain in effect.

Offline verification: run `python3 -B -m unittest test_scraper_supervisor test_scraper_service test_scraper_feed_web` from `scripts/`. The tests cover source replay, parser/cache identity, group reuse, atomic installation, leases, quota backoff, historical clocks, missing values, refresh eligibility and child cleanup.

## American Campus source replay

The supervisor accepts exact American Campus inventory and detail JSON endpoints. In the private database, filter `source_records` by `adapter='acc-floorplans'`. Each `acc_inventory` row describes a plan within a published term. Each `acc_layout` describes an individual layout. Join on both `floorplan_id` and `term_id` when comparing these observations, keeping the capture clocks separate. Adding the two counts would double count plans.

Read `raw_record` for the original fields, including the pricing label, masks, availability, promotion, base and adjusted amounts, fee waivers and suppression flags. An installment per person does not establish monthly rent. Zero adjusted prices do not establish free rent. These historical observations require separate review before any publication.

Run `python -B scripts/replay_acc.py` with the collector interpreter for a read-only preview. Add `--apply` to process complete pending captures in the missing-adapter engineering queue. When originals have moved off disk, replay uses the matching indexed document only if the original SHA-256 can be reproduced. It restores missing gzip files without overwriting existing ones. Failed sources remain pending and cause a nonzero exit. Reruns skip extracted rows. Backfill neither requests publisher pages nor schedules refreshes. New captures use the normal supervisor refresh policy.

## Reviewed tables and classifier quality

Run `python3 -B scripts/benchmark_scraper.py --pages 12 --rows 80` with the collector interpreter. The benchmark registers a synthetic table once, then measures distinct URLs on that publisher. It includes saved-body reads, table validation and SQLite writes. It makes no model or network calls. Compare the published-row digest, parser count, CPU time and elapsed time across revisions on the same machine. This workload measures reviewed table reuse. Live fetch rates depend on the source, holds and network pacing.

A new URL reuses a reviewed table only after a unique header match and a second read of the exact retained body. Extraction, header validation and selector validation share one parsed document for that capture. Incompatible layouts have separate issue IDs. The classifier can register only table evidence present in its own bounded brief. Oversized headers are skipped without hiding later tables. If no valid witness fits, the job goes to engineering without a model call.

Deferral now updates the matching waiting captures and the issue in one transaction. The first service startup also reconciles old decisions where a missing-adapter issue is already deferred and its recorded action is `defer`. Errors, extracted records, unrelated groups, original files and host holds remain unchanged. A table deferral says nothing about the value of surrounding prose. For example, the [UT Law reader](SECTION_INDEX.md) recovers section details outside exam tables.

## Leasing feed replay

Run `python3 -B scripts/replay_leasing.py` with the collector interpreter for a read-only preview. The command checks missing-adapter engineering cases on the registered publishers, validates complete retained bytes and verifies any restoration destination. Add `--apply` to restore missing originals from exact SHA-256 matches and stage their observations. Neither operation requests publisher data or schedules refreshes. Run the preview again to confirm no eligible captures remain.

Use the private `source_records` view and keep capture ID, source URL, source SHA, capture time, archive time, adapter version and source pointer together. Every record keeps its original JSON fields. An empty pointer refers to the entire JSON document.

| Adapter | Records | How to read them |
| --- | --- | --- |
| `cms-floorplans` | `cms_floorplan` | Check the publisher property identifier. Read the displayed range with the pricing note. Zero numeric bounds and deposits can be placeholders. |
| `wp-floorplans` | `wp_floorplan`, `wp_empty_collection` | One post can appear on the list, in several filtered responses and on its own. Compare publisher plus post ID before counting. An empty filtered response says nothing about vacancy. |
| `yugo-ssid` | `yugo_room_option` | Verify all three URL identifiers. Preserve each bathroom and window option separately even when they share one lease identifier. |

Price text and availability are historical observations. An annual lease label does not establish an annual or monthly payment. Missing payment period and payer scope stay unknown. Keep these records separate from public price and availability claims.

## Verify staging integrity

Run `python3 -B scripts/scraper_integrity.py` for a read-only check of the active warehouse or pass `--database /path/to/pipeline.sqlite` for a saved snapshot. It prints counts without URLs or source text. A shared extraction contributes one set of stored records and another observation for every capture containing it.

The command exits nonzero on an empty warehouse, SQLite failure, inconsistent record metadata, broken source links, record-count drift, an invalid refresh target or a pending capture whose group already has a recorded deferral. Its checks cover internal consistency. They do not verify availability of offloaded originals or whether published facts remain current.

## Measure dispatchable coverage

Run `python3 -B scripts/scraper_dispatch.py` on the Mac or supply `--database /path/to/queue.sqlite`. The report separates ready, retry and normal follow-up states from jobs eligible under the scheduler's attempt, hold, due-time and host-cooldown rules. Each blocked row gets one reason. Host counts can overlap across reasons. The role counts and largest publisher hosts use eligible jobs only. The report reads one snapshot without claiming a job. Transport readiness, operator pause and quota checks still apply separately.
