-- Sources whose latest answer was 406. The collector accepts every format, so the site is refusing it.
UPDATE source_state SET paused=1, pause_reason='access_denied', last_outcome='access_denied'
WHERE paused=0 AND (SELECT http_status FROM runs WHERE source_id=source_state.id ORDER BY started_at DESC, id DESC LIMIT 1)=406;
