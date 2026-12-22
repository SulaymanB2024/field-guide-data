# Autonomous scraper lifecycle

> **Mac system retired · December 11, 2026 CT.** The Mac collectors and agent dispatch have stopped. The separate [Cloudflare collector](worker/README.md) runs on its own schedule. Keep the queue, holds, published data and private snapshots intact. The operating instructions below document the former setup. Do not reinstall or restart without a new owner decision.

Former dashboard at 127.0.0.1 on port 8395 is offline.

The standing worker and dashboard run as user LaunchAgents, independently of Codex/model sessions. They start at login and restart after failure. Their state and source code are protected by storage holds on the collection task and North Texas runtime directory.

| Service | Label | Program |
|---|---|---|
| Queue, captures and raw-document FTS index | `com.sulayman.fieldguide.autonomous-sources` | `autonomous_worker.py serve` |
| Loopback control dashboard | `com.sulayman.fieldguide.scraper-dashboard` | `scripts/scraper_feed_web.py --port 8395` |

The worker lives in `coverage-closure-20261130/sources/north-texas` under `/Users/sulaymanbowles/Projects/CodexWork/fg/decision-intelligence-20261129`. Its `autonomous` directory holds `queue.sqlite`, captures, persistent `control.json`, `status.json` and the exclusive `worker.lock`. SQLite leases recover interrupted jobs. The same database holds the searchable raw-document index and original capture/archive clocks. Historical and incomplete retained data remain distinguishable from current complete captures.

Use `/Users/sulaymanbowles/Projects/CodexWork/field-guide-data-collection-20261118/standing/.venv-llm/bin/python -B scripts/scraper_service.py ACTION` from the standing data repository:

- `resume`: persist resume intent, then load/start the single worker service.
- `pause`: persist pause intent; allow the current bounded job to finish, then keep the worker idle. The dashboard's Pause button uses this command.
- `stop`: persist stop/pause intent before unloading the worker service. SIGTERM requests a bounded flush; leases recover after an interrupted exit. Pause intent survives login/restart.
- `status`: report actual launchd PIDs plus queue/index/budget state.
- `qa`: run the queue and autonomous-worker tests without a scrape window.
- `requeue`: recover expired unheld claims only; preserve attempt limits, held/review jobs, retry times and budget reservations.

Dashboard actions use an owner-written, fixed-argument manifest at `~/.local/share/scraper-feed/actions.json`. They never accept a shell command. UI mutations require the existing same-origin/CSRF check. `install-web` restores the separate dashboard service after a verified port handover.

The standing worker uses the existing protected bootstrap, shared outbound admission and source holds. At the user's November 30 request, local daily attempt and download caps are disabled (`--max-requests 0 --max-bytes 0`). Usage counters remain cumulative; no quota counters were reset. Explicit positive quotas remain available for bounded runs. Transport verification happens before claiming or reserving a source job. A persistent source pause prevents new intake. Captures and indexed originals are retained. Source refusal/challenge and certificate review do not become automatic retries or new routes.

Wayback work uses queued archive URLs and retained originals when useful. Archive time, retrieval time and current capture time stay separate. The index does not turn historical prices into current offers. An archive refusal remains a hold.

Queue admission records the student question, expected fields, source role and provenance. First-party offers, fees, tuition, course and deadline sources take priority; unknown links wait for scope review, while corporate navigation, duplicate tracking links and gallery viewers stay outside the active queue. Every campus uses the same ranking. Official sibling-domain links, XML sitemap locations and observed JSON URLs can extend the queue within source scope. Structured text and available PDF text join the searchable original-document index. These are research targets, not verified facts.

The worker rotates across eligible hosts with a two-second source cooldown and a 0.15-second shared dispatch gap, replacing the former one-second gap. Protected outbound requests remain serialized; transport health, backoff and source holds still apply. No local daily attempt or byte cap limits the standing worker.

The earlier Cloudflare manual window stopped at its byte budget on November 30, 2026 and is never restarted or extended by these services. The authorized Cloudflare cron remains separate. The standing queue service does not call `cloud_window.py` or create another manual tick window.

Lifecycle acceptance: verify both service PIDs have launchd as parent, progress advances without a model turn, Pause persists then Resume advances work, one exclusive worker lease remains, search returns an indexed original with provenance, and the dashboard works at 390/1440 pixels. Model sessions can end once these checks pass; the services continue.
