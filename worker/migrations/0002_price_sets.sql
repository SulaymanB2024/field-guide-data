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
  kept_at INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS current_price_set ON price_sets(source_id) WHERE superseded_at IS NULL;
CREATE INDEX IF NOT EXISTS price_set_history ON price_sets(source_id, first_seen DESC);

-- Pages on our own guides are output, not evidence.
UPDATE source_state SET paused=1, pause_reason='own_site' WHERE id IN (
  'housing-6d60b5c11fa71d1c3d40',
  'housing-5dceda99fc0111d1ddf3',
  'housing-eb76b288628c0c78ed2b',
  'housing-03d0684eb3adb2413e9e',
  'housing-5774199c18bb88d8ebc4',
  'housing-4b38d0d1456fbfa01f33');
-- robots.txt on these hosts excludes these exact paths (checked December 22, 2026).
UPDATE source_state SET paused=1, pause_reason='robots_disallowed' WHERE id IN (
  'housing-003f32b0188d9ddff104',
  'housing-be676651942903a22bb1',
  'housing-fb7a6dd5a12e5046f191',
  'housing-f1abea00fdb1e85e89c7',
  'housing-b31120e6d74ee1940473',
  'ut-bent-tree-unit-1',
  'ut-depew-unit-103');
