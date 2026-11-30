# Collection desk

Run `scraper-feed` in a terminal. The desk refreshes every two seconds without starting collectors, making source requests or changing their files.

The top shows confirmed published property-price coverage, a separate pending checkpoint and cloud capture counts. Worker rows show their most recent public progress message, the age of that message and recent tool activity. `RECENT` means a session wrote an activity event within three minutes; `QUIET` means it has not. `IDLE` means its turn ended. These describe observed session activity, not an estimated completion percentage.

Use `1`–`7` to open a worker's full update, Escape to return, `n` / `b` to page through workers, arrow keys to browse update history, `p` to pause, `r` to return to the newest updates and `q` to exit. Worker positions stay stable while they work. `scraper-feed --stream` prints full progress messages as an append-only feed. `scraper-feed --once` prints one snapshot. `NO_COLOR=1` disables color.

Configuration lives at `~/.config/scraper-feed/config.json`:

```json
{
  "roots": {"SESSION_ID_PREFIX": "Collection lead"},
  "run_file": "/path/to/coverage/RUN.json",
  "cloud_file": "/path/to/cloud-window-state.json"
}
```

The feed discovers descendants of each configured session every 15 seconds. It reads the local session index in SQLite read-only mode and incrementally tails only the selected sessions. Analysis, internal agent messages, tool arguments and tool results are excluded. Terminal controls and common credential forms are stripped from public messages. No external model, API or background automation is needed. Quit closes only the viewer.

Install by linking `scripts/scraper_feed.py` to `~/.local/bin/scraper-feed` and making the script executable. Python 3.10+ and a Unix terminal are required. Custom installations can use `--config` and `--state-dir`.

## November 30, 2026

Installed `scraper-feed` on the Mac and connected the three active collection leads and their descendants. Shipped worker details, stable ordering, update history, coverage checkpoints and collector freshness. Six focused checks and live terminal interaction/resize checks passed; the 390 px and 1440 px terminal previews were reviewed. [Source](https://github.com/SulaymanB2024/field-guide-data/blob/main/scripts/scraper_feed.py). Next: the viewer follows new descendants automatically; change the local root configuration when a new collection team starts.
