-- The owner approved asking these refused pages again once a month on December 22, 2026: the 103 that had worked before
-- and were already paused at 16:54 CT that day. Pages refused later are not included.
ALTER TABLE source_state ADD COLUMN refusal_retry_days INTEGER;
UPDATE source_state SET refusal_retry_days=30, next_due=last_attempt + 30 * 86400000
WHERE paused=1 AND pause_reason='access_denied' AND last_success IS NOT NULL AND last_attempt<1797980068000;
CREATE INDEX IF NOT EXISTS refusal_retries ON source_state(next_due, id) WHERE refusal_retry_days IS NOT NULL;
