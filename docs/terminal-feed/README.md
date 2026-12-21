# Worker Feed

> **Historical documentation.** Collection and agent dispatch ended December 11, 2026. The commands below describe the retired system. Do not install or restart it. Use the [published snapshot](../../README.md#start-here) for analysis.

Run `scraper-feed` or double-click `Collection Desk.command`. It follows all recently active Codex teams, live Claude sessions and configured collection jobs, including workers outside the original scraper team. New teams and descendants are discovered automatically. The default Codex window is four hours; completed turns remain visible as idle until they age out. Claude registrations must match a live process, and explicitly idle sessions stay idle.

The full-width chronological stream of all workers opens first. A usage guide stays pinned to the bottom. Press `w` for the worker roster beside the stream on wide terminals, or the worker list on narrow terminals. The overview shows provider counts, activity states, confirmed published data coverage and current cloud collection totals. Written progress drives the stream; routine tool calls update activity indicators without flooding it.

| Key | Action |
|---|---|
| `j` / `k`, arrows | Select a worker; arrows scroll text inside details |
| Enter | Open or close the selected worker's full update and history |
| Escape | Return to the stream |
| Tab | Cycle All, Collection, Search, Sites and Other |
| Space or `p` | Freeze reading while new updates continue to arrive |
| Page Up / Page Down | Browse stream history |
| `g` | Return to following live |
| `w` | Show or hide the worker roster |
| `d` | Switch between the live stream and control dashboard |
| `q` | Close only the viewer |

Paused/history views hold a snapshot of admitted updates. New updates, including older context from a newly discovered worker, count as unread and do not move the text being read. `scraper-feed --stream` appends full messages; late historical context is marked `PRIOR UPDATE`. `--once` prints one view, and `--scope collection` returns to the original configured collection team. `NO_COLOR=1` disables color.

The viewer refreshes once per second and discovers teams every ten seconds. Only changed terminal rows are repainted. Source updates reload the viewer automatically without touching workers. Background viewing reads session metadata, selected public assistant messages and local status files. Reasoning, prompts, internal agent messages, tool arguments and results stay out of the stream.

## Control dashboard

Press `d`, or run `scraper-feed --dashboard`. Use Tab or `j`/`k` to select a panel, Enter for full source details, arrows to read, and Escape to return. `r` refreshes local snapshots. `u` requests one public cloud-status page through the existing transport bootstrap and admission guard; the previous snapshot survives a refusal or timeout. The bounded read runs separately so the UI keeps responding. Quit cancels only its own pending status read.

Panels cover workers, the cloud source queue, the owned North Texas queue, measured Mac CPU/load/disk, transport, holds, reported errors, collector budget and QA/publication checkpoints. CPU comes from successive kernel tick samples. The first sample warms up. Optional remote-PC data appears only when configured; the Mac is the active collection host.

Queue page counts and global enrollment remain distinct. The North Texas queue is a frozen lane inventory; its ready facts do not add to current portfolio coverage. Stale budget figures are labeled as historical and excluded from current remaining-capacity data. Queue details include the owner's existing `status`, `next` and finite `resume` commands. Queue changes, releases and source-policy decisions stay with their existing owners.

Configure `control.queue_file`, `budget_file`, `transport_file`, `guard_file`, `qa_file`, and optional `lane_queue_file` in the local configuration. `transport_bootstrap`, `transport_python` and `worker_origin` enable the explicit cloud-status refresh. No recurring network updater or collector is created.

Configuration is local at `~/.config/scraper-feed/config.json`. `roots` now also supplies readable labels; automatic all-team discovery needs no new session IDs:

```json
{
  "scope": "all",
  "recent_hours": 4,
  "include_claude": true,
  "roots": {"SESSION_ID_PREFIX": "Collection lead"},
  "labels": {"task_path_suffix": "Readable worker name"},
  "run_file": "/path/to/coverage/RUN.json",
  "cloud_file": "/path/to/cloud-window-state.json",
  "transit_file": "/path/to/capmetro-rt/status.json"
}
```

`RECENT` means an activity was observed within three minutes; `QUIET` means no activity was observed in that interval. `IDLE` means the turn ended or the registered session/job explicitly reports idle/stopped. A live application process alone does not mean a task is running. Collector totals and published checkpoints come from their existing status records.

Install by linking executable `scripts/scraper_feed.py` to `~/.local/bin/scraper-feed`. Python 3.10+ and a Unix terminal are required. `--config` and `--state-dir` support other local installations.

## November 30, 2026

Expanded the installed viewer from three collection roots to all recent Codex teams, live Claude registrations and two collection jobs. Shipped the roster/stream layout, topic filters, full worker details, stable history with unread counts, and partial terminal repainting. Seventeen focused checks plus live terminal interaction/resize and 390/1440 visual reviews passed. [Source](https://github.com/SulaymanB2024/field-guide-data/blob/main/scripts/scraper_feed.py). The feed runs locally; no worker coordination or collection schedule changed.

Stream-first update: all-worker streaming now opens full width, with an explicit usage guide pinned below it. The roster is optional at every width. Eighteen focused checks pass; the updated viewer is opened in the foreground at Sulayman's request.

Control-view update: added the operational panels and guarded one-page refresh, keeping the stream first. Thirty-three focused checks, live terminal navigation/resize, measured Mac CPU and an actual guarded status refresh pass. Rendered 390/1440 previews were reviewed; native Terminal capture/browser access was unavailable. Existing collector, queue, hold and release ownership is retained.
