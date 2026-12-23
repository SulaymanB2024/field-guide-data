import {accFloorplanFormat, answered, boundedBody, capture, hashBytes, nextDue, originHost, responseLimit} from './capture.mjs';
import {listsSeveral, priceParser, publicRent, readPrices} from './prices.mjs';
import {sourceIndex, sources} from './sources.mjs';
import approvedSources from './approved-housing-sources.json' with {type: 'json'};

const approvedIndex = new Map(approvedSources.map(source => [source.id, source]));
const priorityHousingIds = approvedSources.filter(source => source.format === accFloorplanFormat).map(source => source.id);
const priorityHousingParams = priorityHousingIds.map(() => '?').join(', ');

// Limits that fit Cloudflare's free plan. Page copies live in four objects of up to 1 GB each, inside the 5 GB an account gets.
// When they are full, page copies stop and price history continues.
const storageLimit = 3_500_000_000;
const pageStores = 4;
// D1 stops at 500 MB per database. Checks stop before that, so what is stored stays readable and correctable.
const databaseLimit = 450_000_000;
const bodyRefresh = 60 * 86_400_000;
const budgetCaps = {
  origin_requests_per_day: [1, 2400],
  captured_bytes_per_day: [8192, 192_000_000],
  sources_per_tick: [1, 6],
};
const originAttemptsPerTick = 12;
const minimumCaptureBudget = 8192;
const minInterval = 15;
const maxInterval = 43_200;

const stateColumns = `id, paused, pause_reason, refusal_retry_days, interval_minutes, next_due, last_attempt, last_success,
  last_outcome, consecutive_failures, good_capture, active_url, etag, last_modified`;
const dataId = /^[a-f0-9-]{36}$/;
const publicRunFields = `id, source_id, mode, source_method, observed_at, started_at, finished_at, requested_url, http_status,
  outcome, detail, content_type, origin_date, archive_time, retry_after, content_length, content_range,
  body_hash, captured_bytes, complete`;

const sql = (db, query, ...args) => db.prepare(query).bind(...args);
const first = (db, query, ...args) => sql(db, query, ...args).first();
const all = async (db, query, ...args) => (await sql(db, query, ...args).all()).results;
const run = (db, query, ...args) => sql(db, query, ...args).run();
const today = now => new Date(now).toISOString().slice(0, 10);

function json(value, status = 200, isPublic = false) {
  const headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'};
  if (isPublic) {
    headers['Cache-Control'] = 'public, max-age=30';
    headers['Access-Control-Allow-Origin'] = '*';
  }
  return Response.json(value, {status, headers});
}

async function authorized(request, secret) {
  const header = request.headers.get('Authorization');
  if (typeof secret !== 'string' || secret.length < 32 || !header?.startsWith('Bearer ') || header.length > 256) return false;
  const encoder = new TextEncoder();
  const [left, right] = await Promise.all([hashBytes(encoder.encode(header.slice(7))), hashBytes(encoder.encode(secret))]);
  let difference = 0;
  for (let index = 0; index < left.length; index++) difference |= left.charCodeAt(index) ^ right.charCodeAt(index);
  return difference === 0;
}

async function withLease(db, work) {
  const token = crypto.randomUUID();
  const now = Date.now();
  const held = await first(db, `UPDATE collector_state SET lock_token=?, locked_until=?
    WHERE id=1 AND locked_until<=? RETURNING id`, token, now + 120_000, now);
  if (!held) return {busy: true};
  try {
    return await work(now);
  } finally {
    await run(db, 'UPDATE collector_state SET lock_token=NULL, locked_until=0 WHERE id=1 AND lock_token=?', token);
  }
}

async function getBudget(db, utcDay) {
  const {results: [row], meta} = await sql(db, `SELECT unique_bytes, COALESCE(origin_requests, 0) AS origin_requests,
    COALESCE(captured_bytes, 0) AS captured_bytes, origin_requests_per_day, captured_bytes_per_day
    FROM collector_state
    LEFT JOIN daily_usage ON utc_day=? WHERE id=1`, utcDay).all();
  return {
    databaseFull: meta.size_after >= databaseLimit,
    bytes: row.captured_bytes_per_day - row.captured_bytes,
    storage: Math.max(0, storageLimit - row.unique_bytes),
    requests: row.origin_requests_per_day - row.origin_requests,
    requestLimit: row.origin_requests_per_day,
  };
}

async function admitRequest(db, utcDay, hostname, sameChain, limit) {
  if (!sameChain) {
    const now = Date.now();
    const admitted = await first(db, `INSERT INTO host_pacing(hostname, next_due) VALUES (?, ?)
      ON CONFLICT(hostname) DO UPDATE SET next_due=excluded.next_due WHERE host_pacing.next_due<=?
      RETURNING hostname`, hostname, now + 60_000, now);
    if (!admitted) return false;
  }
  const admitted = await first(db, `INSERT INTO daily_usage(utc_day, origin_requests) VALUES (?, 1)
    ON CONFLICT(utc_day) DO UPDATE SET origin_requests=origin_requests+1 WHERE origin_requests<?
    RETURNING origin_requests`, utcDay, limit);
  return Boolean(admitted);
}

const pageStore = (env, hash) => env.PAGES.getByName('pages-' + parseInt(hash[0], 16) % pageStores, {locationHint: 'enam'});

async function storePage(env, hash, data) {
  try {
    await pageStore(env, hash).put(hash, data);
    return true;
  } catch (error) {
    console.error(JSON.stringify({event: 'page_not_stored', hash, error: error.name}));
    return false;
  }
}

// One price_sets row covers a run of checks that showed the same amounts. A new row starts when the amounts change.
async function trackPrices(db, source, result, id, finished, current) {
  if (result.outcome === 'unchanged') {
    if (current && current.last_hash !== result.bodyHash) {
      result.bodyHash = null;
      result.detail = 'body_not_kept sha256:' + current.last_hash;
    }
    return {keep: false, statements: () => current ? [sql(db, `UPDATE price_sets SET last_seen=?, confirmations=confirmations+1
      WHERE id=?`, finished, current.id)] : []};
  }
  const {facts, signature, addresses} = await readPrices(result);
  const changed = current?.signature !== signature;
  const due = !current?.body_hash || finished - current.kept_at > bodyRefresh;
  const rents = facts.flatMap(publicRent);
  const values = [JSON.stringify(facts), JSON.stringify(rents), rents.length, priceParser, addresses, result.bodyHash];
  return {
    keep: changed || due || result.downloadAllowed,
    statements: kept => changed ? [
      ...(current ? [sql(db, 'UPDATE price_sets SET superseded_at=? WHERE id=?', finished, current.id)] : []),
      sql(db, `INSERT INTO price_sets(facts, rents, rent_count, parser, addresses, last_hash, id, source_id, signature,
        first_seen, last_seen, body_hash, kept_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      ...values, id, source.id, signature, finished, finished, kept ? result.bodyHash : null, kept ? finished : null),
    ] : [
      sql(db, `UPDATE price_sets SET facts=?, rents=?, rent_count=?, parser=?, addresses=?, last_hash=?, last_seen=?,
        confirmations=confirmations+1, body_hash=COALESCE(?, body_hash), kept_at=COALESCE(?, kept_at) WHERE id=?`,
      ...values, finished, kept ? result.bodyHash : null, kept ? finished : null, current.id),
    ],
  };
}

async function record(env, source, state, result, job, mode, started, utcDay, storage) {
  const db = env.RAW;
  const id = crypto.randomUUID();
  const finished = Date.now();
  const statements = [];
  const isLive = !job && mode !== 'import';
  // A page cut at the fixed response limit is comparable from day to day. One cut short by an error or the daily budget is not.
  const usable = ['captured', 'unchanged'].includes(result.outcome) ||
    (result.outcome === 'partial' && result.bytes.length === responseLimit);
  const [{results: [current]}, {results: [existing]}] = await db.batch([
    sql(db, `SELECT id, signature, last_hash, body_hash, kept_at FROM price_sets
      WHERE source_id=? AND superseded_at IS NULL`, source.id),
    sql(db, 'SELECT hash FROM bodies WHERE hash=?', result.bodyHash ?? null),
  ]);
  const prices = isLive && usable ? await trackPrices(db, source, result, id, finished, current) : null;
  let kept = false;
  if (result.bytes?.length) {
    kept = Boolean(existing);
    if (!existing && (isLive ? prices?.keep : true)) {
      const plain = result.bytes.buffer;
      const zipped = await new Response(new Blob([plain]).stream().pipeThrough(new CompressionStream('gzip'))).arrayBuffer();
      const useGzip = zipped.byteLength < plain.byteLength;
      const payload = useGzip ? zipped : plain;
      kept = payload.byteLength <= storage && await storePage(env, result.bodyHash, payload);
      if (!kept && mode === 'import') return {skipped: 'page_store_unavailable'};
      if (kept) statements.push(sql(db, `INSERT INTO bodies(hash, data, byte_count, storage_bytes, encoding) VALUES (?, x'', ?, ?, ?)`,
        result.bodyHash, plain.byteLength, payload.byteLength, useGzip ? 'gzip' : 'identity'));
    }
    if (!kept) {
      result.detail = [result.detail, 'body_not_kept sha256:' + result.bodyHash].filter(Boolean).join('; ');
      result.bodyHash = null;
      result.downloadAllowed = false;
    }
    statements.push(sql(db, `INSERT INTO daily_usage(utc_day, captured_bytes) VALUES (?, ?)
      ON CONFLICT(utc_day) DO UPDATE SET captured_bytes=captured_bytes+excluded.captured_bytes`,
    utcDay, result.bytes.length));
  }
  statements.push(sql(db, `INSERT INTO runs (
    id, source_id, mode, source_method, observed_at, started_at, finished_at, requested_url, final_url, http_status, outcome, detail,
    content_type, etag, last_modified, origin_date, archive_time, retry_after, content_length, content_range, body_hash,
    captured_bytes, complete, download_allowed, redirects
  ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
  id, source.id, mode, result.sourceMethod ?? (job ? 'wayback' : 'direct_http'), result.observedAt ?? started,
  started, finished, result.requestedUrl, result.finalUrl ?? null, result.httpStatus ?? null,
  result.outcome, result.detail ?? null, result.contentType ?? null, result.etag ?? null,
  result.lastModified ?? null, result.originDate ?? null, result.archiveTime ?? null, result.retryAfter ?? null,
  result.contentLength ?? null, result.contentRange ?? null, result.bodyHash ?? null, result.bytes?.length ?? 0, Number(Boolean(result.complete)),
  Number(Boolean(result.downloadAllowed)), JSON.stringify(result.redirects)));
  if (prices) statements.push(...prices.statements(kept));
  if (job) {
    if (result.outcome !== 'deferred') statements.push(sql(db, 'UPDATE jobs SET finished_run=? WHERE id=?', id, job.id));
  } else if (mode !== 'import') {
    const success = result.outcome === 'captured' || result.outcome === 'unchanged';
    const replaced = result.outcome === 'captured';
    const failures = success ? 0 : (state.consecutive_failures ?? 0) + Number(result.outcome !== 'deferred');
    const blocked = ['access_denied', 'challenge'].includes(result.outcome);
    // A refused page with a retry interval resumes when it answers, and otherwise stays paused until the next interval.
    const monthly = state.refusal_retry_days && (state.paused ? state.pause_reason === 'access_denied' : result.outcome === 'access_denied');
    const reopened = monthly && answered(result);
    const waits = monthly && !reopened && result.outcome !== 'deferred' ? finished + state.refusal_retry_days * 86_400_000 : 0;
    statements.push(sql(db, `INSERT INTO source_state(id) VALUES (?) ON CONFLICT DO NOTHING`, source.id));
    statements.push(sql(db, `UPDATE source_state SET next_due=?, last_attempt=?, last_success=?,
      last_outcome=?, consecutive_failures=?, good_capture=?, active_url=?, etag=?, last_modified=?,
      paused=?, pause_reason=? WHERE id=?`,
    Math.max(waits, nextDue(finished, source, result, failures)), started, success ? finished : (state.last_success ?? null),
    result.outcome, failures, replaced && kept ? result.bodyHash : (state.good_capture ?? null),
    replaced ? result.finalUrl : (state.active_url ?? null), replaced ? result.etag : (state.etag ?? null),
    replaced ? result.lastModified : (state.last_modified ?? null), Number(!reopened && (blocked || Boolean(state.paused))),
    reopened ? null : state.pause_reason ?? (blocked ? result.outcome : null), source.id));
  }
  if (mode !== 'import' && ['rate_limited', 'access_denied', 'challenge'].includes(result.outcome)) {
    const hostname = originHost(new URL(result.finalUrl ?? result.requestedUrl).hostname);
    statements.push(sql(db, `UPDATE host_pacing SET next_due=MAX(next_due, ?) WHERE hostname=?`,
      nextDue(finished, source, result, 1), hostname));
  }
  await db.batch(statements);
  return {id, source_id: source.id, outcome: result.outcome, mode};
}

async function collect(env, source, state, mode, job, tickRequests) {
  const db = env.RAW;
  const now = Date.now();
  const utcDay = today(now);
  const budget = await getBudget(db, utcDay);
  if (budget.databaseFull) return {skipped: 'database_full'};
  if (budget.bytes < minimumCaptureBudget || budget.requests <= 0) return {skipped: 'limit_reached'};
  const result = await capture(source, {
    state, archiveTime: job?.archive_time, budget: budget.bytes,
    admitRequest: async (hostname, sameChain) => {
      if (tickRequests && tickRequests.remaining <= 0) return false;
      const allowed = await admitRequest(db, utcDay, hostname, sameChain, budget.requestLimit);
      if (allowed && tickRequests) tickRequests.remaining--;
      return allowed;
    },
  });
  return record(env, source, state, result, job, mode, now, utcDay, budget.storage);
}

const lookupSource = id => sourceIndex.get(id) ?? approvedIndex.get(id);

async function isEnrolled(db, id) {
  return sourceIndex.has(id) || Boolean(await first(db, 'SELECT id FROM enrolled_sources WHERE id=?', id));
}

const withCadence = (source, state) => ({...source, minutes: state?.interval_minutes ?? source.minutes});

// The free plan allows 50 D1 calls per run, and a batch counts as one. The busiest tick makes 40.
async function tick(env, mode = 'scheduled') {
  const db = env.RAW;
  return withLease(db, async now => {
    const tickRequests = {remaining: originAttemptsPerTick};
    const fixedIds = sources.map(source => source.id);
    const isEnrolledSource = 'EXISTS (SELECT 1 FROM enrolled_sources WHERE enrolled_sources.id=source_state.id)';
    const [settings, fixedStates, priorityStates, retryStates, enrolledStates, pacedHosts, queued] = await db.batch([
      mode === 'scheduled'
        ? sql(db, 'UPDATE collector_state SET last_tick_at=?, ticks=ticks+1 WHERE id=1 RETURNING sources_per_tick', now)
        : sql(db, 'SELECT sources_per_tick FROM collector_state WHERE id=1'),
      sql(db, `SELECT ${stateColumns} FROM source_state
        WHERE id IN (${fixedIds.map(() => '?').join(', ')})`, ...fixedIds),
      sql(db, `SELECT ${stateColumns} FROM source_state
        WHERE paused=0 AND next_due<=? AND ${isEnrolledSource}
        AND id IN (${priorityHousingParams}) ORDER BY next_due, id`, now, ...priorityHousingIds),
      sql(db, `SELECT ${stateColumns} FROM source_state WHERE refusal_retry_days IS NOT NULL
        AND paused=1 AND pause_reason='access_denied' AND next_due<=? ORDER BY next_due, id LIMIT 20`, now),
      sql(db, `SELECT ${stateColumns} FROM source_state
        WHERE paused=0 AND next_due<=? AND ${isEnrolledSource}
        AND id NOT IN (${priorityHousingParams}) ORDER BY next_due, id LIMIT 100`, now, ...priorityHousingIds),
      sql(db, 'SELECT hostname FROM host_pacing WHERE next_due>?', now),
      sql(db, `SELECT jobs.id, source_id, archive_time FROM jobs
        LEFT JOIN source_state ON source_state.id=jobs.source_id
        WHERE finished_run IS NULL AND COALESCE(paused, 0)=0 ORDER BY created_at LIMIT 1`),
    ]);
    const maxAttempts = settings.results[0].sources_per_tick;
    const housingDue = [...priorityStates.results, ...retryStates.results, ...enrolledStates.results];
    const states = new Map([...fixedStates.results, ...housingDue].map(state => [state.id, state]));
    const coreDue = sources.filter(source => {
      const state = states.get(source.id);
      return !state?.paused && (state?.next_due ?? 0) <= now;
    }).sort((left, right) => (states.get(left.id)?.next_due ?? 0) - (states.get(right.id)?.next_due ?? 0));
    const due = [...coreDue, ...housingDue.map(state => lookupSource(state.id)).filter(Boolean)];
    const hosts = new Set(pacedHosts.results.map(row => row.hostname));
    const [job] = queued.results;
    const results = [];
    if (job && lookupSource(job.source_id) && !hosts.has('web.archive.org')) {
      results.push(await collect(env, lookupSource(job.source_id), {}, 'archive', job, tickRequests));
      hosts.add('web.archive.org');
    }
    for (const source of due) {
      if (results.length >= maxAttempts || tickRequests.remaining <= 0 || results.at(-1)?.skipped) break;
      const host = originHost(new URL(source.url).hostname);
      if (hosts.has(host)) continue;
      const state = states.get(source.id) ?? {};
      results.push(await collect(env, withCadence(source, state), state, mode, undefined, tickRequests));
      hosts.add(host);
    }
    if (mode === 'scheduled') {
      await run(db, 'UPDATE collector_state SET last_tick_finished=? WHERE id=1', Date.now());
    }
    return {results};
  });
}

async function status(db, url) {
  const utcDay = today(Date.now());
  const after = url.searchParams.get('after') ?? '';
  if (after && !/^[a-z0-9-]{1,96}$/.test(after)) return json({error: 'invalid_after'}, 400);
  const limit = url.searchParams.has('limit') ? listLimit(url.searchParams.get('limit')) : 100;
  const fixed = sources.filter(source => source.id > after);
  const fixedIds = fixed.map(source => source.id);
  const [states, enrollment, metrics, usage, backlog, freshness, priceCounts] = await db.batch([
    sql(db, `SELECT ${stateColumns} FROM source_state
      WHERE id IN (${fixedIds.map(() => '?').join(', ')})`, ...fixedIds),
    sql(db, `SELECT source_state.* FROM enrolled_sources INNER JOIN source_state USING (id)
      WHERE enrolled_sources.id>? ORDER BY enrolled_sources.id LIMIT ?`, after, limit + 1),
    sql(db, 'SELECT * FROM collector_state WHERE id=1'),
    sql(db, 'SELECT utc_day, origin_requests, captured_bytes FROM daily_usage WHERE utc_day=?', utcDay),
    sql(db, 'SELECT COUNT(*) AS queued FROM jobs WHERE finished_run IS NULL'),
    sql(db, `SELECT MAX(last_success) AS last_usable_at, SUM(paused=0) AS active, SUM(paused) AS paused FROM source_state`),
    sql(db, `SELECT COUNT(*) AS price_sets, SUM(superseded_at IS NULL) AS sources_read,
      SUM(superseded_at IS NULL AND rent_count>0) AS sources_with_rent FROM price_sets`),
  ]);
  const stateMap = new Map([...states.results, ...enrollment.results].map(state => [state.id, state]));
  const joined = [...fixed, ...enrollment.results.map(state => approvedIndex.get(state.id)).filter(Boolean)]
    .sort((left, right) => left.id < right.id ? -1 : left.id === right.id ? 0 : 1);
  const page = joined.slice(0, limit);
  const {last_tick_at, last_tick_finished, ticks, unique_bytes, enrolled_count,
    origin_requests_per_day, captured_bytes_per_day, sources_per_tick} = metrics.results[0];
  const {last_usable_at, active, paused} = freshness.results[0];
  const databaseBytes = metrics.meta.size_after;
  const isCollecting = Date.now() - (last_tick_at ?? 0) < 3_600_000 && Date.now() - (last_usable_at ?? 0) < 86_400_000;
  return json({
    sources: page.map(({id, campus, campuses, family, publisher, url, format, minutes, property_ids}) => {
      const state = stateMap.get(id);
      return {id, campus, campuses, family, publisher, url, format, property_ids, interval_minutes: state?.interval_minutes ?? minutes,
        paused: Boolean(state?.paused), pause_reason: state?.pause_reason ?? null,
        refusal_retry_days: state?.refusal_retry_days ?? null, next_due: state?.next_due || null, last_attempt: state?.last_attempt ?? null,
        last_success: state?.last_success ?? null, last_outcome: state?.last_outcome ?? null,
        consecutive_failures: state?.consecutive_failures ?? 0, latest_body_hash: state?.good_capture ?? null};
    }),
    next_after: joined.length > limit ? page.at(-1).id : null,
    collector: {is_collecting: isCollecting, last_usable_at, last_tick_at, last_tick_finished, ticks, unique_bytes,
      storage_full: storageLimit - unique_bytes < minimumCaptureBudget, database_bytes: databaseBytes,
      database_full: databaseBytes >= databaseLimit, enrolled_count, active_sources: active, paused_sources: paused},
    prices: priceCounts.results[0],
    core_sources: sources.length,
    approved_additional_sources: approvedSources.length,
    daily_usage: usage.results[0] ?? {utc_day: utcDay, origin_requests: 0, captured_bytes: 0},
    queued_backfills: backlog.results[0].queued,
    limits: {unique_body_bytes: storageLimit, database_bytes: databaseLimit, captured_bytes_per_day, origin_requests_per_day, sources_per_tick,
      origin_requests_per_tick: originAttemptsPerTick},
  }, 200, true);
}

function listLimit(value) {
  return /^\d{1,3}$/.test(value ?? '') ? Math.max(1, Math.min(100, Number(value))) : 25;
}

async function history(db, url, dataOnly = false) {
  const source = url.searchParams.get('source');
  const mode = url.searchParams.get('mode');
  const cursor = url.searchParams.get('before');
  if (source && !lookupSource(source)) return json({error: 'unknown_source'}, 404);
  if (mode && !['scheduled', 'manual', 'archive', 'import'].includes(mode)) return json({error: 'invalid_mode'}, 400);
  if (cursor && !/^\d{1,15}:[a-f0-9-]{36}$/.test(cursor)) return json({error: 'invalid_before'}, 400);
  const filters = [];
  const args = [];
  if (dataOnly) filters.push('download_allowed=1');
  if (source) {
    filters.push('source_id=?');
    args.push(source);
  }
  if (mode) {
    filters.push('mode=?');
    args.push(mode);
  }
  if (cursor) {
    const [started, id] = cursor.split(':');
    filters.push('(started_at, id) < (?, ?)');
    args.push(Number(started), id);
  }
  const limit = listLimit(url.searchParams.get('limit'));
  const where = filters.length ? 'WHERE ' + filters.join(' AND ') : '';
  const rows = await all(db, `SELECT ${publicRunFields} FROM runs ${where}
    ORDER BY started_at DESC, id DESC LIMIT ?`, ...args, limit + 1);
  const page = rows.slice(0, limit);
  const last = page.at(-1);
  const nextBefore = rows.length > limit ? `${last.started_at}:${last.id}` : null;
  if (dataOnly) return json({data: page.map(row => ({...row, download_url: '/v1/data/' + row.id})),
    next_before: nextBefore}, 200, true);
  return json({runs: page, next_before: nextBefore}, 200, true);
}

const iso = time => time ? new Date(time).toISOString() : null;
const csvCell = value => /[",\n]/.test(value ?? '') ? `"${String(value).replaceAll('"', '""')}"` : value ?? '';
const campusesOf = source => source.campuses ?? [source.campus];

// Advertised rents read automatically from each source page. Without `history` only the latest set per source is returned.
async function prices(db, url, csvFor) {
  const sourceId = url.searchParams.get('source');
  const campus = url.searchParams.get('campus');
  const after = url.searchParams.get('after') ?? '';
  const isHistory = url.searchParams.get('history') === '1';
  if (sourceId && !lookupSource(sourceId)) return json({error: 'unknown_source'}, 404);
  if (campus && !/^[a-z0-9-]{1,40}$/.test(campus)) return json({error: 'invalid_campus'}, 400);
  if (after && !/^[a-z0-9-]{1,96}$/.test(after)) return json({error: 'invalid_after'}, 400);
  if (isHistory && !sourceId) return json({error: 'history_requires_source'}, 400);
  const fields = 'source_id, first_seen, last_seen, superseded_at, confirmations, rents, rent_count, addresses';
  const rows = isHistory
    ? await all(db, `SELECT ${fields} FROM price_sets WHERE source_id=? ORDER BY first_seen DESC LIMIT 500`, sourceId)
    : await all(db, `SELECT ${fields} FROM price_sets WHERE superseded_at IS NULL AND rent_count>0
      AND source_id>? AND (source_id=? OR ? IS NULL) ORDER BY source_id`, after, sourceId, sourceId);
  const matches = rows.map(row => ({row, source: lookupSource(row.source_id)}))
    .filter(({source}) => source && (!campus || campusesOf(source).includes(campus)))
    .map(({row, source}) => {
      const several = source.property_ids?.length > 1 || listsSeveral(row.addresses, row.rent_count);
      return {row, source, several, propertyIds: several ? [] : source.property_ids ?? []};
    });
  if (csvFor) {
    const lines = ['source_id,campuses,property_ids,several_properties,source_url,amount_min,amount_max,currency,cadence,per,bedrooms,basis,first_seen,last_seen,superseded_at'];
    for (const {row, source, several, propertyIds} of matches) {
      for (const rent of JSON.parse(row.rents)) {
        lines.push([source.id, campusesOf(source).join(' '), propertyIds.join(' '), several ? 'yes' : 'no', source.url, rent.min, rent.max, 'USD',
          rent.cadence, rent.per, rent.bedrooms, rent.basis, iso(row.first_seen), iso(row.last_seen), iso(row.superseded_at)].map(csvCell).join(','));
      }
    }
    // The Workers runtime compresses the body itself when this header is set.
    const accepts = csvFor.cf?.clientAcceptEncoding ?? csvFor.headers.get('Accept-Encoding') ?? '';
    return new Response(lines.join('\n') + '\n', {headers: {'Content-Type': 'text/csv; charset=utf-8',
      ...(/\bgzip\b/.test(accepts) ? {'Content-Encoding': 'gzip'} : {}), 'Vary': 'Accept-Encoding',
      'Cache-Control': 'public, max-age=3600', 'Access-Control-Allow-Origin': '*', 'X-Content-Type-Options': 'nosniff'}});
  }
  const limit = isHistory ? 500 : url.searchParams.has('limit') ? listLimit(url.searchParams.get('limit')) : 100;
  const page = matches.slice(0, limit);
  return json({
    method: 'Read automatically from the page at source_url and not reviewed by a person. Null means the page did not state it beside the amount. Where several_properties is true, the page lists more than one property, so its rents are not credited to any of them.',
    prices: page.map(({row, source, several, propertyIds}) => ({source_id: source.id, campuses: campusesOf(source), property_ids: propertyIds, several_properties: several,
      source_url: source.url, first_seen: iso(row.first_seen), last_seen: iso(row.last_seen), superseded_at: iso(row.superseded_at),
      checks: row.confirmations, currency: 'USD', rents: JSON.parse(row.rents)})),
    next_after: matches.length > limit ? page.at(-1).source.id : null,
  }, 200, true);
}

async function readPage(env, {hash, encoding, data}) {
  const inline = new Uint8Array(data);
  const stored = inline.length ? inline : await pageStore(env, hash).get(hash);
  if (!stored) return null;
  const body = new Blob([stored]).stream();
  return encoding === 'gzip' ? body.pipeThrough(new DecompressionStream('gzip')) : body;
}

const privateFile = {'Content-Type': 'application/octet-stream', 'Content-Disposition': 'attachment; filename="capture.bin"',
  'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'};

async function pageByHash(env, hash) {
  const row = await first(env.RAW, 'SELECT hash, encoding, data FROM bodies WHERE hash=?', hash);
  const body = row && await readPage(env, row);
  return body ? new Response(body, {headers: privateFile}) : json({error: 'body_unavailable'}, 404);
}

async function download(env, id, publicData) {
  const row = await first(env.RAW, `SELECT content_type, hash, encoding, data FROM runs
    INNER JOIN bodies ON body_hash=hash WHERE runs.id=? AND (download_allowed=1 OR ?=0)`, id, Number(publicData));
  const body = row && await readPage(env, row);
  if (!body) return json({error: 'body_unavailable'}, 404);
  const mediaType = row.content_type?.toLowerCase().startsWith('text/csv') ? 'text/csv; charset=utf-8' : 'application/json; charset=utf-8';
  return new Response(body, {headers: {
    ...privateFile,
    ...(publicData ? {
      'Content-Type': mediaType,
      'Content-Disposition': `attachment; filename="data.${mediaType.startsWith('text/csv') ? 'csv' : 'json'}"`,
      'Cache-Control': 'public, max-age=86400, immutable',
      'Access-Control-Allow-Origin': '*',
    } : {}),
    'X-Content-Sha256': row.hash,
  }});
}

async function register(request, db) {
  const body = await boundedBody(request, 256_000);
  if (!body.complete) return json({error: 'registry_body_limit'}, 413);
  let records;
  try {
    records = JSON.parse(new TextDecoder().decode(body.bytes));
  } catch {
    return json({error: 'invalid_registry_json'}, 400);
  }
  if (!Array.isArray(records) || records.length < 1 || records.length > 100) {
    return json({error: 'registry_requires_one_to_100_records'}, 400);
  }
  const selected = new Map();
  for (const record of records) {
    const source = approvedIndex.get(record?.id);
    if (!source || record.url !== source.url || record.campus !== source.campus) {
      return json({error: 'unapproved_registry_entry', source_id: record?.id ?? null}, 400);
    }
    selected.set(source.id, source);
  }
  const result = await withLease(db, async now => {
    const statements = [];
    for (const source of selected.values()) {
      statements.push(sql(db, 'INSERT OR IGNORE INTO enrolled_sources(id, enrolled_at) VALUES (?, ?) RETURNING id', source.id, now));
      statements.push(sql(db, `INSERT OR IGNORE INTO source_state(id, next_due) VALUES (?, ?)`, source.id, now));
    }
    const counts = await db.batch(statements);
    const newlyEnrolled = counts.filter((_, index) => index % 2 === 0).reduce((sum, result) => sum + result.results.length, 0);
    return {accepted: selected.size, newly_enrolled: newlyEnrolled};
  });
  return json(result, result.busy ? 409 : 200);
}

async function importCapture(request, env, source, params) {
  const db = env.RAW;
  const method = params.get('method');
  if (!['browser', 'wayback', 'common_crawl', 'manual_http', 'factual_export'].includes(method)) {
    return json({error: 'invalid_source_method'}, 400);
  }
  const observedAt = Date.parse(params.get('observed_at'));
  const observed = params.get('observed_at') ?? '';
  if (!/^\d{4}-\d{2}-\d{2}T.*Z$/.test(observed) || !Number.isFinite(observedAt) ||
    observedAt < 631_152_000_000 || observedAt > Date.now() + 60_000) {
    return json({error: 'invalid_observed_at', format: 'ISO 8601 UTC'}, 400);
  }
  const contentType = request.headers.get('Content-Type')?.slice(0, 128) ?? 'application/octet-stream';
  const isPublic = params.get('publish') === 'facts';
  const isJson = /^application\/json(?:;|$)/i.test(contentType);
  const isCsv = /^text\/csv(?:;|$)/i.test(contentType);
  const incomplete = params.get('complete') === 'false';
  const evidenceUrl = params.get('evidence_url');
  if (evidenceUrl) {
    try {
      const parsed = new URL(evidenceUrl);
      if (evidenceUrl.length > 2048 || parsed.protocol !== 'https:' || parsed.username || parsed.password) {
        return json({error: 'invalid_evidence_url'}, 400);
      }
    } catch {
      return json({error: 'invalid_evidence_url'}, 400);
    }
  }
  const archiveTime = params.get('archive_time');
  if (archiveTime && !/^\d{14}$/.test(archiveTime)) return json({error: 'invalid_archive_timestamp'}, 400);
  const httpStatus = params.has('http_status') ? Number(params.get('http_status')) : null;
  if (httpStatus !== null && (!Number.isInteger(httpStatus) || httpStatus < 100 || httpStatus > 599)) {
    return json({error: 'invalid_http_status'}, 400);
  }
  if (isPublic && (method !== 'factual_export' || (!isJson && !isCsv) || incomplete ||
    (httpStatus !== null && (httpStatus < 200 || httpStatus > 299)))) {
    return json({error: 'public_import_requires_complete_json_or_csv_factual_export'}, 400);
  }
  const result = await withLease(db, async now => {
    const utcDay = today(now);
    const budget = await getBudget(db, utcDay);
    const room = Math.min(budget.bytes, budget.storage);
    if (room <= 0) return {skipped: 'limit_reached'};
    const {bytes, complete} = await boundedBody(request, Math.min(1_500_000, room));
    if (!complete) return {error: 'upload_exceeds_byte_limit'};
    if (bytes.length === 0) return {error: 'body_required'};
    if (isPublic) {
      try {
        const payload = new TextDecoder('utf-8', {fatal: true}).decode(bytes);
        if (isJson) {
          const data = JSON.parse(payload);
          if (!data || typeof data !== 'object') return {error: 'factual_export_requires_object_or_array'};
        } else if (!payload.slice(0, 4096).split(/\r?\n/, 1)[0].includes(',')) {
          return {error: 'factual_export_requires_csv_header'};
        }
      } catch {
        return {error: 'invalid_public_factual_export'};
      }
    }
    return record(env, source, {}, {
      requestedUrl: source.url, finalUrl: evidenceUrl, redirects: [], sourceMethod: method, observedAt, archiveTime,
      contentType, httpStatus, outcome: incomplete ? 'partial_import' : 'imported', complete: !incomplete,
      downloadAllowed: isPublic, bytes, bodyHash: await hashBytes(bytes),
    }, null, 'import', now, utcDay, budget.storage);
  });
  return json(result, result.busy ? 409 : result.error ? 400 : result.skipped ? 429 : 201);
}

async function setBudgets(db, params) {
  const values = {};
  for (const [name, [minimum, maximum]] of Object.entries(budgetCaps)) {
    if (!params.has(name)) continue;
    const value = Number(params.get(name));
    if (!Number.isInteger(value) || value < minimum || value > maximum) {
      return json({error: 'invalid_budget', field: name, minimum, maximum}, 400);
    }
    values[name] = value;
  }
  const names = Object.keys(values);
  if (!names.length) return json({error: 'budget_value_required'}, 400);
  const result = await withLease(db, () => first(db, `UPDATE collector_state SET
    ${names.map(name => name + '=?').join(', ')} WHERE id=1
    RETURNING origin_requests_per_day,captured_bytes_per_day,sources_per_tick`, ...Object.values(values)));
  return json(result, result.busy ? 409 : 200);
}

// Moves page copies written before the page store existed out of D1. Each one is read back and checked first.
async function movePages(env, after) {
  const rows = await all(env.RAW, `SELECT hash, encoding, data FROM bodies WHERE hash>? AND length(data)>0 ORDER BY hash LIMIT 10`, after);
  const checked = [];
  for (const {hash, encoding, data} of rows) {
    await pageStore(env, hash).put(hash, new Uint8Array(data).buffer);
    const copy = await readPage(env, {hash, encoding, data: []});
    if (await hashBytes(new Uint8Array(await new Response(copy).arrayBuffer())) !== hash) return json({error: 'copy_differs', hash}, 500);
    checked.push(sql(env.RAW, `UPDATE bodies SET data=x'' WHERE hash=?`, hash));
  }
  if (checked.length) await env.RAW.batch(checked);
  return json({moved: checked.length, next_after: rows.at(-1)?.hash ?? null});
}

async function admin(request, env, url) {
  const db = env.RAW;
  const params = url.searchParams;
  const sync = url.pathname === '/v1/admin/tick';
  if (request.method === 'GET') {
    const hash = url.pathname.match(/^\/v1\/admin\/page\/([a-f0-9]{64})$/)?.[1];
    if (hash) return pageByHash(env, hash);
    const match = url.pathname.match(/^\/v1\/admin\/(capture|run)\/([a-f0-9-]{36})$/);
    if (!match) return json({error: 'unknown_endpoint'}, 404);
    if (match[1] === 'capture') return download(env, match[2], false);
    const row = await first(db, 'SELECT * FROM runs WHERE id=?', match[2]);
    return row ? json({...row, redirects: JSON.parse(row.redirects)}) : json({error: 'unknown_run'}, 404);
  }
  if (request.method !== 'POST') return json({error: 'method_not_allowed'}, 405);
  if (url.pathname === '/v1/admin/budgets') return setBudgets(db, params);
  if (url.pathname === '/v1/admin/register') return register(request, db);
  if (url.pathname === '/v1/admin/move-pages') return movePages(env, params.get('after') ?? '');
  if (sync) {
    const result = await tick(env, 'manual');
    return json(result, result.busy ? 409 : 200);
  }

  const action = url.pathname.match(/^\/v1\/admin\/(pause|resume|interval|run-now|backfill|import)$/)?.[1];
  if (!action) return json({error: 'unknown_endpoint'}, 404);
  const source = lookupSource(params.get('source'));
  if (!source || !await isEnrolled(db, source.id)) return json({error: 'unknown_source'}, 404);

  if (action === 'import') return importCapture(request, env, source, params);

  const minutes = Number(params.get('minutes'));
  if (action === 'interval' && (!Number.isInteger(minutes) || minutes < minInterval || minutes > maxInterval)) {
    return json({error: 'invalid_interval', min: minInterval, max: maxInterval}, 400);
  }
  const timestamp = params.get('timestamp');
  if (action === 'backfill' && !/^\d{14}$/.test(timestamp ?? '')) {
    return json({error: 'invalid_archive_timestamp', format: 'YYYYMMDDhhmmss UTC'}, 400);
  }
  const result = await withLease(db, async now => {
    const state = await first(db, `SELECT ${stateColumns} FROM source_state WHERE id=?`, source.id) ?? {};
    if (action === 'run-now') return collect(env, withCadence(source, state), state, 'manual');
    if (action === 'backfill') {
      const id = crypto.randomUUID();
      const job = await first(db, `INSERT INTO jobs(id, source_id, archive_time, created_at) VALUES (?, ?, ?, ?)
        ON CONFLICT(source_id, archive_time) DO UPDATE SET source_id=excluded.source_id RETURNING id, finished_run`,
      id, source.id, timestamp, now);
      return {source_id: source.id, archive_job: job.id, finished_run: job.finished_run, paused: Boolean(state.paused)};
    }
    await run(db, 'INSERT INTO source_state(id) VALUES (?) ON CONFLICT DO NOTHING', source.id);
    if (action === 'pause') await run(db, 'UPDATE source_state SET paused=1, pause_reason=? WHERE id=?', 'manual', source.id);
    if (action === 'resume') await run(db, 'UPDATE source_state SET paused=0, pause_reason=NULL, next_due=? WHERE id=?', now, source.id);
    if (action === 'interval') await run(db, 'UPDATE source_state SET interval_minutes=?, next_due=? WHERE id=?',
      minutes, state.last_attempt ? state.last_attempt + minutes * 60_000 : now, source.id);
    return {source_id: source.id, action, interval_minutes: action === 'interval' ? minutes : undefined};
  });
  return json(result, result.busy ? 409 : action === 'backfill' ? 202 : 200);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    try {
      if (url.pathname.startsWith('/v1/admin/')) {
        if (!await authorized(request, env.COLLECTOR_ADMIN_TOKEN)) return json({error: 'unauthorized'}, 401);
        return await admin(request, env, url);
      }
      if (request.method !== 'GET') return json({error: 'method_not_allowed'}, 405);
      if (url.pathname === '/' || url.pathname === '/v1/status') return await status(env.RAW, url);
      if (url.pathname === '/v1/runs') return await history(env.RAW, url);
      if (url.pathname === '/v1/data') return await history(env.RAW, url, true);
      if (url.pathname === '/v1/prices') return await prices(env.RAW, url);
      if (url.pathname === '/v1/prices.csv') return await prices(env.RAW, url, request);
      if (url.pathname.startsWith('/v1/data/') && dataId.test(url.pathname.slice(9))) {
        return await download(env, url.pathname.slice(9), true);
      }
      return json({error: 'unknown_endpoint'}, 404);
    } catch (error) {
      console.error(JSON.stringify({event: 'collector_request_failed', error: error.name}));
      return json({error: 'collector_unavailable'}, 503);
    }
  },
  async scheduled(controller, env) {
    const result = await tick(env);
    console.log(JSON.stringify({event: 'collector_tick', cron: controller.cron,
      scheduled_at: controller.scheduledTime, ...result}));
  },
};
