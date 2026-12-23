CREATE TABLE IF NOT EXISTS source_state (
  id TEXT PRIMARY KEY,
  paused INTEGER NOT NULL DEFAULT 0,
  pause_reason TEXT,
  refusal_retry_days INTEGER,
  interval_minutes INTEGER,
  next_due INTEGER NOT NULL DEFAULT 0,
  last_attempt INTEGER,
  last_success INTEGER,
  last_outcome TEXT,
  consecutive_failures INTEGER NOT NULL DEFAULT 0,
  good_capture TEXT,
  active_url TEXT,
  etag TEXT,
  last_modified TEXT
);

CREATE TABLE IF NOT EXISTS host_pacing (
  hostname TEXT PRIMARY KEY,
  next_due INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  archive_time TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  finished_run TEXT,
  UNIQUE (source_id, archive_time)
);
CREATE INDEX IF NOT EXISTS queued_jobs ON jobs(created_at) WHERE finished_run IS NULL;

-- data is empty: the page itself is in a PageStore object (index.mjs), under the same hash.
CREATE TABLE IF NOT EXISTS bodies (
  hash TEXT PRIMARY KEY,
  data BLOB NOT NULL,
  byte_count INTEGER NOT NULL,
  storage_bytes INTEGER NOT NULL,
  encoding TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  mode TEXT NOT NULL CHECK (mode IN ('scheduled', 'manual', 'archive', 'import')),
  source_method TEXT NOT NULL,
  observed_at INTEGER NOT NULL,
  started_at INTEGER NOT NULL,
  finished_at INTEGER NOT NULL,
  requested_url TEXT NOT NULL,
  final_url TEXT,
  http_status INTEGER,
  outcome TEXT NOT NULL,
  detail TEXT,
  content_type TEXT,
  etag TEXT,
  last_modified TEXT,
  origin_date TEXT,
  archive_time TEXT,
  retry_after TEXT,
  content_length TEXT,
  content_range TEXT,
  body_hash TEXT REFERENCES bodies(hash),
  captured_bytes INTEGER,
  complete INTEGER NOT NULL DEFAULT 0,
  download_allowed INTEGER NOT NULL DEFAULT 0,
  redirects TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS run_data_time ON runs(started_at DESC, id DESC) WHERE download_allowed=1;
CREATE INDEX IF NOT EXISTS runs_source_time ON runs(source_id, started_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS runs_mode_time ON runs(mode, started_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS runs_time ON runs(started_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS collector_state (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  lock_token TEXT,
  locked_until INTEGER NOT NULL DEFAULT 0,
  last_tick_at INTEGER,
  last_tick_finished INTEGER,
  ticks INTEGER NOT NULL DEFAULT 0,
  unique_bytes INTEGER NOT NULL DEFAULT 0,
  enrolled_count INTEGER NOT NULL DEFAULT 0,
  origin_requests_per_day INTEGER NOT NULL DEFAULT 1200,
  captured_bytes_per_day INTEGER NOT NULL DEFAULT 128000000,
  sources_per_tick INTEGER NOT NULL DEFAULT 6
);
INSERT OR IGNORE INTO collector_state(id) VALUES (1);

CREATE TRIGGER IF NOT EXISTS track_body_bytes
AFTER INSERT ON bodies
BEGIN
  UPDATE collector_state SET unique_bytes = unique_bytes + NEW.storage_bytes WHERE id = 1;
END;

CREATE TABLE IF NOT EXISTS daily_usage (
  utc_day TEXT PRIMARY KEY,
  origin_requests INTEGER NOT NULL DEFAULT 0,
  captured_bytes INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS enrolled_sources (
  id TEXT PRIMARY KEY,
  enrolled_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS due_sources ON source_state(next_due, id) WHERE paused=0;
CREATE INDEX IF NOT EXISTS refusal_retries ON source_state(next_due, id) WHERE refusal_retry_days IS NOT NULL;

CREATE TRIGGER IF NOT EXISTS track_enrollment
AFTER INSERT ON enrolled_sources
BEGIN
  UPDATE collector_state SET enrolled_count = enrolled_count + 1 WHERE id = 1;
END;

-- One row per stretch of checks that showed the same dollar amounts on a source page.
CREATE TABLE IF NOT EXISTS price_sets (
  id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  signature TEXT NOT NULL,
  first_seen INTEGER NOT NULL,
  last_seen INTEGER NOT NULL,
  superseded_at INTEGER,
  confirmations INTEGER NOT NULL DEFAULT 1,
  facts TEXT NOT NULL,
  rents TEXT NOT NULL,
  rent_count INTEGER NOT NULL,
  parser INTEGER NOT NULL,
  last_hash TEXT NOT NULL,
  body_hash TEXT REFERENCES bodies(hash),
  kept_at INTEGER,
  addresses INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS current_price_set ON price_sets(source_id) WHERE superseded_at IS NULL;
CREATE INDEX IF NOT EXISTS price_set_history ON price_sets(source_id, first_seen DESC);
