import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import test from 'node:test';
import approved from './approved-housing-sources.json' with {type: 'json'};
import app from './worker.mjs';
import {accFloorplanFormat, capture} from './capture.mjs';
import {sources} from './sources.mjs';

const token = 'f'.repeat(48);
const scheme = readFileSync(new URL('schema.sql', import.meta.url), 'utf8');
const root = 'https://collector.test';

function database() {
  const db = new DatabaseSync(':memory:');
  db.exec(scheme);
  return {
    db,
    binding: {
      prepare(query) {
        return {bind(...parameters) {
          const statement = db.prepare(query);
          parameters = parameters.map(value => value instanceof ArrayBuffer ? new Uint8Array(value) : value);
          return {
            async first() { return statement.get(...parameters) ?? null; },
            async all() { return {results: statement.all(...parameters)}; },
            async run() { return {meta: statement.run(...parameters)}; },
          };
        }};
      },
      async batch(statements) {
        db.exec('BEGIN');
        try {
          const results = [];
          for (const statement of statements) {
            const result = await statement.all();
            const changes = db.prepare('SELECT changes() AS changes').get().changes;
            result.meta = {changes: changes + result.results.filter(row => typeof row.id === 'string' && row.id.startsWith('housing-')).length};
            results.push(result);
          }
          db.exec('COMMIT');
          return results;
        } catch (error) {
          db.exec('ROLLBACK');
          throw error;
        }
      },
    },
  };
}

function fixture() {
  const {db, binding} = database();
  const env = {RAW: binding, COLLECTOR_ADMIN_TOKEN: token};
  async function request(path, {method = 'GET', authenticated = false, body, headers} = {}) {
    const options = new Headers(headers);
    if (authenticated) options.set('Authorization', 'Bearer ' + token);
    return app.fetch(new Request(root + path, {method, headers: options, body}), env);
  }
  const post = (path, options = {}) => request('/v1/admin/' + path, {method: 'POST', authenticated: true, ...options});
  return {db, env, request, post};
}

test('redirect policy rejects unapproved origin before admission or network', async () => {
  const hostnames = [];
  const pulled = [];
  const result = await capture({url: 'https://approved.test/data'}, {
    budget: 100_000, admitRequest: async hostname => hostnames.push(hostname),
    send: async url => {
      pulled.push(url);
      return new Response('', {status: 302, headers: {Location: 'https://outside.test/private'}});
    },
  });
  assert.deepEqual(hostnames, ['approved.test']);
  assert.deepEqual(pulled, ['https://approved.test/data']);
  assert.equal(result.outcome, 'redirect_not_allowed');
  assert.equal(result.redirects[0].status, 302);
});

test('body limit stores a byte-accurate prefix and preserves 206 metadata', async () => {
  const result = await capture({url: 'https://approved.test/data'}, {
    budget: 5, admitRequest: async () => true,
    send: async () => new Response('αβγδ', {status: 206, headers: {'Content-Length': '8'}}),
  });
  assert.deepEqual(Array.from(result.bytes), [206, 177, 206, 178, 206]);
  assert.equal(result.outcome, 'partial_response');
  assert.equal(result.complete, false);
  assert.equal(result.contentLength, '8');
  assert.equal(result.detail, 'body_limit');
});

test('archive redirects can change archive timestamp but cannot change the embedded source', async () => {
  const source = {url: 'https://approved.test/data?region=a'};
  const pulled = [];
  const result = await capture(source, {
    archiveTime: '20240101000000', budget: 100_000, admitRequest: async () => true,
    send: async url => {
      pulled.push(url);
      return pulled.length === 1
        ? new Response('', {status: 302, headers: {Location: '/web/20240101001000id_/' + source.url}})
        : new Response('<html>archived</html>');
    },
  });
  assert.equal(pulled.length, 2);
  assert.equal(result.archiveTime, '20240101001000');
  assert.equal(result.outcome, 'captured');
});

test('auth, pause, run-now, host pacing, ETag and latest successful body', async t => {
  const {db, env, request, post} = fixture();
  let attempts = 0;
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    attempts += 1;
    assert.equal(url, 'https://libcal.lib.utexas.edu/widget/hours/grid?iid=3085&format=json&weeks=20&systemTime=0');
    if (attempts === 1) {
      return Response.json([{branch: 'Library', hours: '8-12'}], {headers: {ETag: '"v1"'}});
    }
    if (attempts === 2) {
      assert.equal(options.headers.get('If-None-Match'), '"v1"');
      return new Response(null, {status: 304});
    }
    return new Response('slow down', {status: 429, headers: {'Retry-After': '3600'}});
  });
  assert.equal((await request('/v1/admin/pause?source=ut-libcal', {method: 'POST'})).status, 401);
  assert.equal((await post('pause?source=ut-libcal')).status, 200);
  assert.equal((await post('interval?source=ut-libcal&minutes=5')).status, 400);
  assert.equal((await post('interval?source=ut-libcal&minutes=120')).status, 200);

  const initial = await (await post('run-now?source=ut-libcal')).json();
  assert.equal(initial.outcome, 'captured');
  const publicData = await (await request('/v1/data?source=ut-libcal')).json();
  assert.equal(publicData.data.length, 1);
  assert.deepEqual(await (await request(publicData.data[0].download_url)).json(), [{branch: 'Library', hours: '8-12'}]);
  const raw = await request('/v1/admin/capture/' + initial.id, {authenticated: true});
  assert.equal(raw.headers.get('Content-Type'), 'application/octet-stream');
  assert.equal(raw.headers.get('X-Content-Sha256'), publicData.data[0].body_hash);

  assert.equal((await (await post('run-now?source=ut-libcal')).json()).outcome, 'deferred');
  db.exec('UPDATE host_pacing SET next_due=0');
  assert.equal((await (await post('run-now?source=ut-libcal')).json()).outcome, 'unchanged');
  db.exec('UPDATE host_pacing SET next_due=0');
  assert.equal((await (await post('run-now?source=ut-libcal')).json()).outcome, 'rate_limited');
  assert.ok(db.prepare('SELECT next_due FROM host_pacing').get().next_due > Date.now() + 3_500_000);

  const status = await (await request('/v1/status')).json();
  const current = status.sources.find(source => source.id === 'ut-libcal');
  assert.equal(current.paused, true);
  assert.equal(current.last_outcome, 'rate_limited');
  assert.equal(current.interval_minutes, 120);
  assert.equal(current.latest_body_hash, publicData.data[0].body_hash);
  assert.equal(status.daily_usage.origin_requests, 3);
  assert.equal((await post('resume?source=ut-libcal')).status, 200);
  const firstPage = await (await request('/v1/runs?source=ut-libcal&limit=1')).json();
  const secondPage = await (await request('/v1/runs?source=ut-libcal&limit=1&before=' + firstPage.next_before)).json();
  assert.equal(firstPage.runs[0].outcome, 'rate_limited');
  assert.equal(secondPage.runs[0].outcome, 'unchanged');

  assert.equal((await post('budgets?origin_requests_per_day=2401')).status, 400);
  const budgets = await (await post('budgets?origin_requests_per_day=3&captured_bytes_per_day=8192&sources_per_tick=1')).json();
  assert.deepEqual(Object.fromEntries(Object.entries(budgets)), {
    origin_requests_per_day: 3, captured_bytes_per_day: 8192, sources_per_tick: 1,
  });
  await app.scheduled({cron: '*/5 * * * *', scheduledTime: Date.now()}, env);
  assert.equal(attempts, 3);
});

test('approved bulk enrollment is idempotent and rejects altered approved URLs', async () => {
  const {request, post} = fixture();
  const source = approved[0];
  const send = records => post('register', {body: JSON.stringify(records)});
  const invalid = await send([{...source, url: 'https://127.0.0.1/secret'}]);
  assert.equal(invalid.status, 400);
  assert.deepEqual(await (await send([source])).json(), {accepted: 1, newly_enrolled: 1});
  assert.deepEqual(await (await send([source])).json(), {accepted: 1, newly_enrolled: 0});
  const status = await (await request('/v1/status?limit=2')).json();
  assert.equal(status.sources[0].id, source.id);
  assert.equal(status.sources.length, 2);
  const nextPage = await (await request('/v1/status?limit=2&after=' + status.next_after)).json();
  assert.notEqual(status.sources[1].id, nextPage.sources[0].id);
});

test('private browser snapshot preserves bytes and source timestamp, public facts remain downloadable', async () => {
  const {db, request, post} = fixture();
  const time = '2024-02-09T17:29:12Z';
  const prefix = 'import?source=ut-bent-tree-unit-1&observed_at=' + time;
  const html = '<!doctype html><p>Old terms</p>'.repeat(120);
  const internal = await post(prefix + '&method=browser&http_status=200&complete=false', {
    body: html, headers: {'Content-Type': 'text/html'},
  });
  assert.equal(internal.status, 201);
  const {id} = await internal.json();
  assert.equal((await request('/v1/data/' + id)).status, 404);
  const raw = await request('/v1/admin/capture/' + id, {authenticated: true});
  assert.equal(await raw.text(), html);
  assert.equal(db.prepare('SELECT encoding FROM bodies').get().encoding, 'gzip');
  const audit = await (await request('/v1/admin/run/' + id, {authenticated: true})).json();
  assert.equal(audit.observed_at, Date.parse(time));
  assert.equal(audit.complete, 0);
  assert.equal(audit.http_status, 200);
  assert.equal(audit.source_method, 'browser');

  const data = [{rent: 1100, cadence: 'monthly'}];
  const published = await post(prefix + '&method=factual_export&publish=facts', {
    body: JSON.stringify(data), headers: {'Content-Type': 'application/json'},
  });
  assert.equal(published.status, 201);
  const evidence = await (await request('/v1/data?mode=import')).json();
  assert.equal(evidence.data.length, 1);
  assert.deepEqual(await (await request(evidence.data[0].download_url)).json(), data);

  const archive = 'backfill?source=ut-bent-tree-unit-1&timestamp=20240209172912';
  const queued = await (await post(archive)).json();
  assert.equal((await (await post(archive)).json()).archive_job, queued.archive_job);
});

test('six due sources are checked in one scheduled tick, one initial request per host', async t => {
  const {env, request} = fixture();
  const contacted = new Set();
  t.mock.method(globalThis, 'fetch', async url => {
    const host = new URL(url).hostname.replace(/^www\./, '');
    assert.equal(contacted.has(host), false);
    contacted.add(host);
    return new Response('<html>housing</html>');
  });
  await app.scheduled({cron: '*/5 * * * *', scheduledTime: Date.now()}, env);
  const status = await (await request('/v1/status')).json();
  assert.equal(contacted.size, 6);
  assert.equal(status.limits.origin_requests_per_day, 1200);
  assert.equal(status.limits.captured_bytes_per_day, 128_000_000);
  assert.equal(status.limits.sources_per_tick, 6);
  assert.equal(status.collector.ticks, 1);
  assert.ok(status.collector.last_tick_finished >= status.collector.last_tick_at);
});

test('native housing lists precede the older bulk backlog and scheduled bodies stay private', async t => {
  const {db, env, request, post} = fixture();
  const [older, ...backlog] = approved.filter(source => !source.format).slice(0, 101);
  const native = approved.find(source => source.id === 'housing-9f543bcb9b37d908855b');
  const sameHost = approved.find(source => source.id === 'housing-42b941ba50402bfc45aa');
  const records = [older, ...backlog];
  const register = body => post('register', {body: JSON.stringify(body)});
  assert.equal((await register(records.slice(0, 100))).status, 200);
  assert.equal((await register(records.slice(100))).status, 200);
  db.exec('UPDATE source_state SET next_due=1');
  for (const source of sources) {
    db.prepare('INSERT INTO source_state(id, paused) VALUES (?, 1)').run(source.id);
  }
  assert.equal((await register([native, sameHost])).status, 200);
  db.prepare('UPDATE source_state SET next_due=2 WHERE id=?').run(native.id);
  const document = {FloorplanListID: 402, Terms: [{Attributes: [{MinPrice: 1000, MaxPrice: 1200}]}]};
  const contacted = [];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    contacted.push(url);
    if (url !== native.url) return new Response('<html>housing</html>');
    assert.match(options.headers.get('Accept'), /^application\/json/);
    return Response.json(document);
  });

  await app.scheduled({cron: '*/5 * * * *', scheduledTime: Date.now()}, env);
  assert.equal(contacted[0], native.url);
  assert.equal(contacted.includes(sameHost.url), false);
  assert.ok(contacted.length > 1 && contacted.length <= 6);

  const history = await (await request('/v1/runs?source=' + native.id + '&mode=scheduled')).json();
  const [run] = history.runs;
  assert.equal(run.outcome, 'captured');
  assert.equal(run.complete, 1);
  assert.equal((await request('/v1/data/' + run.id)).status, 404);
  const privatePath = '/v1/admin/capture/' + run.id;
  assert.equal((await request(privatePath)).status, 401);
  const raw = await request(privatePath, {authenticated: true});
  assert.equal(raw.headers.get('X-Content-Sha256'), run.body_hash);
  assert.deepEqual(await raw.json(), document);
});

test('native housing validates the full response and matching list without trusting legacy validators', async () => {
  const source = {url: 'https://approved.test/floorplans/402', format: accFloorplanFormat, publicData: true};
  const state = {active_url: source.url, etag: '"legacy"', good_capture: 'legacy'};
  const run = document => capture(source, {
    state, budget: 100_000, admitRequest: async () => true,
    send: async (url, {headers}) => {
      assert.equal(headers.has('If-None-Match'), false);
      return new Response(document);
    },
  });
  const valid = await run('{"FloorplanListID":402,"Terms":[]}');
  assert.equal(valid.outcome, 'captured');
  assert.equal(valid.downloadAllowed, false);
  for (const bad of ['{"FloorplanListID":526,"Terms":[]}', '{"FloorplanListID":402,"Terms":[{}]}', '{"FloorplanListID":402']) {
    assert.equal((await run(bad)).outcome, 'unexpected_format');
  }
});
