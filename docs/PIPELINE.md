# Field Guide data pipeline

> **Historical documentation.** The Mac collectors and agent dispatch ended December 11, 2026, and the commands below describe that retired system. Collection now runs in the separate [Cloudflare Worker](../worker/README.md). Do not install or restart it. Use the [published snapshot](../README.md#start-here) for analysis.

## Layers

| Layer | Location | Contents |
| --- | --- | --- |
| Raw | Private warehouse releases | Original source bodies, structured exports, capture metadata and original images. Partial and unmatched sources remain available. |
| Normalized | Private dated increments | Rent observations, promotion terms, fees, lease terms, property/source identities and media associations. Each row links to its original source. |
| Warehouse | Private SQLite and compressed tables | Linked records across campuses, source versions and observations over time. |
| Research | Private working tables; selected public releases | Configuration histories, price-change pairs, campus coverage and report-specific samples. |

The public repository holds collection and processing code plus selected data already published by the guides. The detailed research repository is private. Large snapshots use release assets rather than Git blobs; additions can be released without rebuilding the full baseline.

## Observation model

Capture time, archive time, printed effective date and lease/academic term are separate fields. Property, floor plan and exact unit are distinct identities. Prices retain their advertised currency, payer scope and payment cadence. Promotions retain literal wording, conditions, deadlines and source price; an expired promotion remains part of its history.

Normalization adds useful fields without replacing the original source. Unknown values remain null. Matching uses campus identifiers, original source IDs and address evidence. A source-only listing can remain unmatched while its prices, photos and terms stay available.

Research tables compare the same configuration and payment basis over time. They retain the contributing observations, rather than averaging unrelated room types or treating missing fees as zero. Coverage tables show the campuses and configurations represented in each research sample.

## Collection and local stability

The Cloudflare collector runs independently of the Mac; its source registry, schedules and controls are documented in [worker/README.md](../worker/README.md). Local hard-source and media jobs add captures to the same collection workflow.

Local jobs share one outbound lease using `scripts/network_guard.py`. Every complete fetch/read or bounded command uses the lease. The guard checks the authenticated local proxy health endpoint, current proxy memory, descriptor headroom and host load. Two transport failures trigger a shared five-minute cooldown. The existing fixed-exit proxy guard remains in place.

```sh
export FG_NET_GUARD_STATE=/path/to/shared/local/network-state
python3 scripts/network_guard.py status
python3 scripts/network_guard.py run -- gh release upload TAG PART --repo OWNER/PRIVATE_REPO
```

Python collectors can use `with network_guard.request('source'):` around the complete request/read, or apply `guard_fetcher(AdaptiveFetcher)` once. Use one internal worker. Do not wrap an entire long-running collection queue in the command lease.

`scripts/upload_chunks.py` transfers one part of at most 32 MiB at a time through the same lease, records ordered part sizes and digests, and reuses verified uploads on resume. No proxy restart or policy change is part of collection recovery.

Small, explicitly registered text and JSON sources can use `scripts/bounded_http.py`. Each capture has a ten-second deadline and 512 KiB limits on both encoded and decoded bytes. A partial body retains its prefix and status. JavaScript is retained as source text; this reader does not execute it. Under high host load, all small-source workers share a one-request-per-minute allowance.

The internal fixed-exit proof uses its own 16 KiB cap and the same serialized health-checked lane. It does not consume a student-data minute, including when a concurrent refresh makes its HTTP call unnecessary. Failed proofs have a separate shared one-minute cooldown. Data fetches still verify a fresh, route-bound proof under their own lease.

If a queued proof expires before any source request, its unused data slot is restored and the bounded collector refreshes the proof once. Actual source responses, TLS failures, timeouts and zero-body responses retain their pacing and holds.

`scripts/finite_jobs.py tick CONFIG` starts configured jobs once, prevents duplicate workers with per-job locks, and retries unsuccessful processes after their configured cooldown. Every configuration requires an absolute end time. A completed process is not restarted, and a running process group is stopped at its deadline. The overnight operator uses a temporary user LaunchAgent to call this command; it creates no indefinite acquisition schedule. This supplements the separately scheduled Cloudflare collector.

Frozen compressed CSV snapshots can also be stored on private dataset branches with a reconstruction script and SHA-256 map. The main catalog links each immutable snapshot. This keeps immediately usable rent tables available while larger raw and media archives are transferred.

For the private draft research release, `upload_chunks.py --bounded-transfer --chunk-mib 8` allows one known-size upload of at most 8 MiB per two minutes while source collection continues. Repository privacy and exact release identity are checked before transfer, and each upload response must confirm its size and SHA-256. The subprocess timeout is 55 seconds. The shared guard checks health again after transfer and suspends this transfer lane after a timeout, HTTP 408 or loss of readiness. Source refusals and collection rules remain independent.
