import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import test from 'node:test';
import {gzipSync} from 'node:zlib';
import approved from './approved-housing-sources.json' with {type: 'json'};
import app from './worker.mjs';
import {accFloorplanFormat, capture, nextDue} from './capture.mjs';
import {extractPrices} from './prices.mjs';
import {sources} from './sources.mjs';

const token = 'f'.repeat(48);
const scheme = readFileSync(new URL('schema.sql', import.meta.url), 'utf8');
const root = 'https://collector.test';

function database() {
  const db = new DatabaseSync(':memory:');
  db.exec(scheme);
  const usage = {calls: 0, size: 0};
  return {
    db,
    usage,
    binding: {
      prepare(query) {
        return {bind(...parameters) {
          const statement = db.prepare(query);
          parameters = parameters.map(value => value instanceof ArrayBuffer ? new Uint8Array(value) : value);
          return {
            rows: () => statement.all(...parameters),
            async first() { usage.calls++; return statement.get(...parameters) ?? null; },
            async all() { usage.calls++; return {results: this.rows(), meta: {size_after: usage.size}}; },
            async run() { usage.calls++; return {meta: statement.run(...parameters)}; },
          };
        }};
      },
      async batch(statements) {
        usage.calls++;
        db.exec('BEGIN');
        try {
          const results = [];
          for (const statement of statements) {
            const result = {results: statement.rows()};
            const changes = db.prepare('SELECT changes() AS changes').get().changes;
            result.meta = {size_after: usage.size, changes: changes + result.results.filter(row => typeof row.id === 'string' && row.id.startsWith('housing-')).length};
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

function pageStores() {
  const stores = new Map();
  return {
    stores,
    getByName(name) {
      if (!stores.has(name)) stores.set(name, new Map());
      const pages = stores.get(name);
      return {
        async put(hash, data) { pages.set(hash, data.slice(0)); },
        async get(hash) { return pages.get(hash) ?? null; },
      };
    },
  };
}

function fixture() {
  const {db, binding, usage} = database();
  const env = {RAW: binding, PAGES: pageStores(), COLLECTOR_ADMIN_TOKEN: token};
  async function request(path, {method = 'GET', authenticated = false, body, headers} = {}) {
    const options = new Headers(headers);
    if (authenticated) options.set('Authorization', 'Bearer ' + token);
    return app.fetch(new Request(root + path, {method, headers: options, body}), env);
  }
  const post = (path, options = {}) => request('/v1/admin/' + path, {method: 'POST', authenticated: true, ...options});
  return {db, env, usage, request, post};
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
  // Runs are listed by start time, so no two may share a millisecond.
  let clock = Date.now();
  t.mock.method(Date, 'now', () => ++clock);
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
  const {hash, encoding, bytes} = db.prepare('SELECT hash, encoding, length(data) AS bytes FROM bodies').get();
  assert.deepEqual([encoding, bytes], ['gzip', 0], 'the page itself is outside D1');
  assert.equal((await request('/v1/admin/page/' + hash)).status, 401);
  assert.equal(await (await request('/v1/admin/page/' + hash, {authenticated: true})).text(), html);
  assert.equal((await request('/v1/admin/page/' + 'a'.repeat(64), {authenticated: true})).status, 404);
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

test('a site that answers 406 is treated as a refusal and is not asked again', async t => {
  const {db, request, post} = fixture();
  let attempts = 0;
  t.mock.method(globalThis, 'fetch', async (url, {headers}) => {
    attempts += 1;
    assert.match(headers.get('Accept'), /\*\/\*/);
    return new Response(null, {status: 406});
  });
  assert.equal((await (await post('run-now?source=ut-libcal')).json()).outcome, 'access_denied');
  const current = (await (await request('/v1/status')).json()).sources.find(source => source.id === 'ut-libcal');
  assert.equal(current.paused, true);
  assert.equal(current.pause_reason, 'access_denied');
  assert.equal(attempts, 1);

  // The migration applies the same rule to sources whose latest recorded answer was already 406.
  const migration = readFileSync(new URL('migrations/0004_pause_refusals.sql', import.meta.url), 'utf8');
  const paused = () => db.prepare('SELECT paused FROM source_state WHERE id=?').get('ut-libcal').paused;
  db.exec("UPDATE source_state SET paused=0, pause_reason=NULL WHERE id='ut-libcal'");
  db.exec(migration);
  assert.equal(paused(), 1);
  db.exec("UPDATE source_state SET paused=0, pause_reason=NULL WHERE id='ut-libcal'; UPDATE runs SET http_status=200");
  db.exec(migration);
  assert.equal(paused(), 0);
});

test('a refused page that used to work is asked again monthly and stays paused until it answers', async t => {
  const {db, env, request, post} = fixture();
  const day = 86_400_000;
  let status = 200;
  let attempts = 0;
  t.mock.method(globalThis, 'fetch', async () => {
    attempts += 1;
    return new Response(status === 200 ? '{}' : null, {status, headers: {'Content-Type': 'application/json'}});
  });
  const row = () => ({...db.prepare('SELECT paused, pause_reason, next_due, last_attempt FROM source_state WHERE id=?').get('ut-libcal')});
  // Leaves only this page due, then lets the schedule run once.
  const month = async () => {
    db.exec(`UPDATE source_state SET next_due=${Date.now() + 90 * day} WHERE id<>'ut-libcal';
      UPDATE source_state SET next_due=1 WHERE id='ut-libcal'; UPDATE host_pacing SET next_due=0`);
    await app.scheduled({cron: '*/5 * * * *', scheduledTime: Date.now()}, env);
  };
  for (const {id} of sources) db.prepare('INSERT OR IGNORE INTO source_state(id) VALUES (?)').run(id);
  await month();
  assert.equal(attempts, 1);
  status = 403;
  await month();
  assert.equal(row().pause_reason, 'access_denied');
  await month();
  assert.equal(attempts, 2, 'a refused page without a retry interval is left alone');

  db.exec("UPDATE source_state SET refusal_retry_days=30 WHERE id='ut-libcal'");
  for (const answer of [403, 500]) {
    status = answer;
    await month();
    assert.equal(row().paused, 1);
    assert.equal(row().pause_reason, 'access_denied');
    assert.ok(row().next_due - row().last_attempt >= 30 * day);
  }
  assert.equal(attempts, 4);
  await app.scheduled({cron: '*/5 * * * *', scheduledTime: Date.now()}, env);
  assert.equal(attempts, 4, 'not asked again before the month is up');

  status = 200;
  await month();
  assert.equal(attempts, 5);
  assert.equal(row().paused, 0);
  assert.equal(row().pause_reason, null);
  assert.ok(row().next_due - Date.now() < 30 * day);

  await post('pause?source=ut-libcal');
  await month();
  assert.equal(attempts, 5, 'a page paused by hand is never retried');
  const listed = (await (await request('/v1/status')).json()).sources.find(source => source.id === 'ut-libcal');
  assert.equal(listed.refusal_retry_days, 30);
});

test('the monthly retry covers only refused pages that worked before the approval', () => {
  const migration = readFileSync(new URL('migrations/0005_monthly_retries.sql', import.meta.url), 'utf8');
  const db = new DatabaseSync(':memory:');
  db.exec(scheme.replace(/^.*refusal_retr.*\n/gm, ''));
  const add = db.prepare('INSERT INTO source_state(id, paused, pause_reason, last_success, last_attempt) VALUES (?, ?, ?, ?, ?)');
  const before = 1797000000000;
  add.run('approved', 1, 'access_denied', before, before);
  add.run('never-worked', 1, 'access_denied', null, before);
  add.run('refused-later', 1, 'access_denied', before, 1797982551931);
  add.run('manual', 1, 'manual', before, before);
  add.run('working', 0, null, before, before);
  db.exec(migration);
  assert.deepEqual(db.prepare('SELECT id, next_due FROM source_state WHERE refusal_retry_days=30').all().map(row => ({...row})),
    [{id: 'approved', next_due: before + 30 * 86_400_000}]);
});

test('a source that keeps failing settles at one check a week and a working one keeps its interval', () => {
  const minutes = (outcome, failures) => nextDue(0, {minutes: 1440}, {outcome}, failures) / 60_000;
  assert.deepEqual([1, 2, 8, 20].map(failures => minutes('http_error', failures)), [15, 30, 1920, 10_080]);
  assert.equal(minutes('not_found', 1), 1440);
  assert.equal(minutes('not_found', 20), 10_080);
  assert.equal(minutes('captured', 0), 1440);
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

test('the busiest tick stays inside the free plan: 50 D1 calls and 50 outside requests', async t => {
  const {env, usage, request} = fixture();
  let requests = 0;
  t.mock.method(globalThis, 'fetch', async url => {
    requests++;
    return url.includes('moved=1') ? new Response('<html>housing</html>')
      : new Response(null, {status: 302, headers: {Location: '?moved=1'}});
  });
  await app.scheduled({cron: '*/5 * * * *', scheduledTime: Date.now()}, env);
  assert.equal(requests, 12);
  assert.equal(usage.calls, 40);
  assert.equal((await (await request('/v1/status')).json()).daily_usage.origin_requests, 12);
});

test('checks stop before D1 reaches the free plan limit', async t => {
  const {db, env, usage, request} = fixture();
  usage.size = 450_000_000;
  const contact = t.mock.method(globalThis, 'fetch', async () => new Response('<html>housing</html>'));
  await app.scheduled({cron: '*/5 * * * *', scheduledTime: Date.now()}, env);
  assert.equal(contact.mock.callCount(), 0);
  assert.equal(db.prepare('SELECT COUNT(*) AS count FROM runs').get().count, 0);
  const {collector, limits} = await (await request('/v1/status')).json();
  assert.deepEqual([collector.database_full, collector.database_bytes, limits.database_bytes], [true, 450_000_000, 450_000_000]);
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

test('price extraction keeps amount, cadence, unit and bedrooms separate and leaves the unstated null', () => {
  const read = html => extractPrices(html).facts.map(({kind, min, max, cadence, per, bedrooms}) => [kind, min, max, cadence, per, bedrooms]);
  assert.deepEqual(read('<h2>2 Bed | 2 Bath</h2><p>Starting at <b>$1,099</b>&nbsp;/ month per bed</p>'), [['rent', 1099, null, 'month', 'bed', 2]]);
  assert.deepEqual(read('<p>Studio from $1,450 - $1,600</p>'), [['rent', 1450, 1600, null, null, 0]]);
  assert.deepEqual(read('RENT $1,800 Square Feet 950 BED / BATH 4 bd / 3.5 ba'), [['rent', 1800, null, null, null, 4]]);
  assert.deepEqual(read('Application Fee: $50 Security Deposit: $500 Pet rent is $20 per month Covered parking $75/month'),
    [['fee', 50, null, null, null, null], ['deposit', 500, null, null, null, null], ['pet', 20, null, 'month', null, null],
      ['parking', 75, null, 'month', null, null]]);
  assert.deepEqual(read('<li>Rent under $900/month</li>').map(([kind]) => kind), ['other']);
  assert.deepEqual(read('$500 Monthly Rent Credit').map(([kind]) => kind), ['offer']);
  assert.deepEqual(extractPrices('Total Monthly Leasing Price $1,020 /month Base Rent $995').facts.map(fact => [fact.min, fact.basis]), [[1020, 'total'], [995, 'base']]);
  assert.deepEqual(read('<script>var fee = "$400 rent"</script><p>Call for rates</p>'), []);
  const scripted = price => extractPrices(`<script>{"minRent":"${price}"}</script>`);
  assert.deepEqual(scripted(900).facts, []);
  assert.notEqual(scripted(900).signature, scripted(950).signature);
});

const pricedPage = (rent, note = '') => `<html><p>2 bed 2 bath Starting at $${rent} / month</p><p>${note}</p></html>`;
const page = (body, etag) => () => new Response(body, {headers: {'Content-Type': 'text/html', ...(etag ? {ETag: etag} : {})}});

// Runs one source through successive responses, letting host pacing expire between checks.
async function observe(t, {db, post}, responses) {
  const source = approved.find(entry => entry.format !== accFloorplanFormat && !entry.publicData);
  const registered = await post('register', {body: JSON.stringify([source]), headers: {'Content-Type': 'application/json'}});
  assert.equal(registered.status, 200);
  const sent = [];
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; });
  for (const response of responses) {
    globalThis.fetch = async (url, options) => {
      sent.push(new Headers(options.headers).get('If-None-Match'));
      return response();
    };
    db.exec('UPDATE host_pacing SET next_due=0');
    const result = await post('run-now?source=' + source.id);
    assert.equal(result.status, 200, await result.clone().text());
  }
  return {source, sent, runs: db.prepare('SELECT outcome, detail, body_hash, captured_bytes FROM runs ORDER BY rowid').all(),
    sets: db.prepare('SELECT * FROM price_sets ORDER BY rowid').all()};
}

test('a page is stored again only when its amounts change, and every check still extends the price record', async t => {
  const setup = fixture();
  const {db, request} = setup;
  const {source, sent, runs, sets} = await observe(t, setup, [
    page(pricedPage('1,000', 'first'), '"a"'), page(pricedPage('1,000', 'reworded'), '"b"'),
    () => new Response(null, {status: 304}), page(pricedPage('1,050', 'third'), '"c"'),
  ]);
  assert.deepEqual(runs.map(run => run.outcome), ['captured', 'captured', 'unchanged', 'captured']);
  assert.deepEqual(sent, [null, '"a"', '"b"', '"b"']);
  assert.equal(db.prepare('SELECT COUNT(*) AS count FROM bodies').get().count, 2);
  assert.ok(runs[0].body_hash && runs[3].body_hash);
  assert.equal(runs[1].body_hash, null);
  assert.match(runs[1].detail, /^body_not_kept sha256:[0-9a-f]{64}$/);
  assert.equal(runs[2].body_hash, null, 'a 304 must not claim the older stored page is what the source still serves');
  assert.equal(runs[2].detail, runs[1].detail);
  assert.equal(sets.length, 2);
  assert.equal(sets[0].confirmations, 3);
  assert.ok(sets[0].superseded_at >= sets[0].last_seen);
  assert.equal(sets[1].superseded_at, null);

  const current = await (await request('/v1/prices?source=' + source.id)).json();
  assert.equal(current.prices.length, 1);
  assert.deepEqual(current.prices[0].rents, [{min: 1050, max: null, cadence: 'month', per: null, bedrooms: 2, basis: null}]);
  assert.equal(current.prices[0].source_url, source.url);
  const past = await (await request('/v1/prices?history=1&source=' + source.id)).json();
  assert.deepEqual(past.prices.map(entry => entry.rents[0].min).sort(), [1000, 1050]);
  const csv = await (await request('/v1/prices.csv?campus=' + (source.campuses ?? [source.campus])[0])).text();
  assert.equal(csv.trim().split('\n').length, 2);
  assert.match(csv, /,1050,,USD,month,,2,/);
  assert.doesNotMatch(JSON.stringify([current, past]) + csv, /Starting at|third/, 'page text stays private');
  assert.equal((await request('/v1/prices?history=1')).status, 400);
  assert.equal((await request('/v1/prices?source=unknown')).status, 404);
  assert.equal((await request('/v1/prices?campus=a%27b')).status, 400);
});

test('a full body store never stops collection or price history', async t => {
  const setup = fixture();
  setup.db.exec('UPDATE collector_state SET unique_bytes=3500000000');
  const {runs, sets} = await observe(t, setup, [page(pricedPage('1,000')), page(pricedPage('1,050'))]);
  assert.deepEqual(runs.map(run => [run.outcome, run.body_hash]), [['captured', null], ['captured', null]]);
  assert.deepEqual(sets.map(set => JSON.parse(set.rents)[0].min), [1000, 1050]);
  assert.equal(setup.db.prepare('SELECT COUNT(*) AS count FROM bodies').get().count, 0);
  const {collector} = await (await setup.request('/v1/status')).json();
  assert.equal(collector.storage_full, true);
  assert.ok(collector.last_usable_at > 0);
});

test('a page store that fails costs the copy of a page, not its prices', async t => {
  const setup = fixture();
  const working = setup.env.PAGES;
  setup.env.PAGES = {getByName: () => ({put: async () => { throw new Error('unavailable'); }})};
  t.mock.method(console, 'error', () => {});
  const failed = await observe(t, setup, [page(pricedPage('1,000'))]);
  assert.deepEqual([failed.runs[0].outcome, failed.runs[0].body_hash], ['captured', null]);
  assert.equal(JSON.parse(failed.sets[0].rents)[0].min, 1000);
  const upload = () => setup.post('import?source=ut-bent-tree-unit-1&observed_at=2024-02-09T17:29:12Z&method=browser', {body: 'page'});
  assert.equal((await upload()).status, 429);
  assert.equal(setup.db.prepare('SELECT COUNT(*) AS count FROM bodies').get().count, 0);

  setup.env.PAGES = working;
  assert.equal((await upload()).status, 201);
  const retried = await observe(t, setup, [page(pricedPage('1,000'))]);
  assert.ok(retried.runs.at(-1).body_hash, 'the next check keeps the page');
  assert.equal(retried.sets.length, 1);
});

test('older page copies move out of D1 only after the copy reads back intact', async () => {
  const {db, env, request, post} = fixture();
  const pages = Array.from({length: 12}, (unused, index) => `<p>Page ${index}</p>`.repeat(index + 1));
  const hashes = pages.map(text => createHash('sha256').update(text).digest('hex'));
  const add = db.prepare('INSERT INTO bodies(hash, data, byte_count, storage_bytes, encoding) VALUES (?, ?, ?, ?, ?)');
  pages.forEach((text, index) => {
    const data = index % 2 ? gzipSync(text) : Buffer.from(text);
    add.run(hashes[index], data, text.length, data.length, index % 2 ? 'gzip' : 'identity');
  });
  const {unique_bytes: before} = db.prepare('SELECT unique_bytes FROM collector_state').get();
  const inDatabase = () => db.prepare('SELECT COUNT(*) AS count FROM bodies WHERE length(data)>0').get().count;

  const first = await (await post('move-pages')).json();
  assert.deepEqual(first, {moved: 10, next_after: hashes.toSorted()[9]});
  assert.equal(inDatabase(), 2);
  const working = env.PAGES;
  env.PAGES = {getByName: () => ({put: async () => {}, get: async () => gzipSync('damaged')})};
  assert.equal((await post('move-pages?after=' + first.next_after)).status, 500);
  assert.equal(inDatabase(), 2, 'a copy that differs leaves the original in place');
  env.PAGES = working;
  assert.equal((await (await post('move-pages?after=' + first.next_after)).json()).moved, 2);
  assert.deepEqual(await (await post('move-pages')).json(), {moved: 0, next_after: null});
  for (const [index, hash] of hashes.entries()) {
    assert.equal(await (await request('/v1/admin/page/' + hash, {authenticated: true})).text(), pages[index]);
  }
  assert.equal(db.prepare('SELECT unique_bytes FROM collector_state').get().unique_bytes, before);
  assert.ok(env.PAGES.stores.size > 1);
});

test('a page cut short by the daily budget does not register as a price change', async t => {
  const setup = fixture();
  const long = pricedPage('1,000') + ' '.repeat(20_000) + '<p>Rent $1,400</p>';
  const first = await observe(t, setup, [page(long)]);
  setup.db.exec('UPDATE daily_usage SET captured_bytes=(SELECT captured_bytes_per_day FROM collector_state) - 10000');
  const second = await observe(t, setup, [page(long)]);
  assert.equal(second.runs[1].outcome, 'partial');
  assert.equal(second.sets.length, 1);
  assert.equal(second.sets[0].confirmations, first.sets[0].confirmations);
});

test('the migrations build the same price table as a fresh install', () => {
  const migrated = new DatabaseSync(':memory:');
  migrated.exec(scheme.slice(0, scheme.indexOf('-- One row per stretch of checks')));
  for (const name of ['0002_price_sets', '0003_page_addresses']) {
    migrated.exec(readFileSync(new URL(`migrations/${name}.sql`, import.meta.url), 'utf8'));
  }
  const fresh = new DatabaseSync(':memory:');
  fresh.exec(scheme);
  for (const query of ['PRAGMA table_info(price_sets)', "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='price_sets' ORDER BY name"]) {
    assert.deepEqual(migrated.prepare(query).all(), fresh.prepare(query).all());
  }
  assert.equal(migrated.prepare('PRAGMA table_info(price_sets)').all().length, 15);
});

test('search filters, move-in offers, deposits and add-ons are not published as rent', () => {
  const rents = text => extractPrices(text).facts.filter(fact => fact.kind === 'rent').map(fact => fact.min);
  assert.deepEqual(rents('Bedrooms Price Range No Min. $500 $600 $700 $800 $900 No Max $600 $700 $800 $900 View Details RENT $1,600 BED / BATH 2 bd / 2 ba'), [1600]);
  // A real price list labels each amount, so a rising run of round rents still counts.
  assert.deepEqual(rents('Studio rent $1,000 Single rent $1,100 Double rent $1,200 Loft rent $1,300'), [1000, 1100, 1200, 1300]);
  assert.deepEqual(rents('Lease now and first month&#39;s rent only $399! Contact us'), []);
  assert.deepEqual(rents('Pay no first month&#39;s rent! 2 Bedroom 1 Bath 799 sqft Starting at $887'), [887]);
  assert.deepEqual(rents('Pre-lease and get $500 in monthly rent credits. Floor plan transfer: $350'), []);
  assert.deepEqual(rents('For example, the traditional security deposit for a 4x4 Townhome is $1,020.'), []);
  assert.deepEqual(rents('Rooms are included with rent and can be shared for an additional $350/month'), []);
  assert.deepEqual(rents('Suite pricing. The $400 initial deposit is refundable. Double occupancy lease: $200/month'), []);
});

test('rents on a list of many properties are not credited to one property', async t => {
  const {db, request} = fixture();
  const id = 'housing-001ed0c4b90167fb595e';
  const listing = Array.from({length: 7}, (unused, index) => `<p>${100 + index} Oak St</p><p>Rent $${900 + index * 7}/month</p>`).join('');
  const read = extractPrices(listing);
  assert.equal(read.addresses, 7);
  const add = db.prepare(`INSERT INTO price_sets(id, source_id, signature, first_seen, last_seen, facts, rents, rent_count, parser, last_hash, addresses)
    VALUES (?, ?, 's', 1, 2, '[]', ?, ?, 2, 'h', ?)`);
  const rents = JSON.stringify(read.facts.map(({min, max, cadence, per, bedrooms, basis}) => ({min, max, cadence, per, bedrooms, basis})));
  add.run('one', id, rents, 7, 7);
  const [listed] = (await (await request('/v1/prices?source=' + id)).json()).prices;
  assert.equal(listed.several_properties, true);
  assert.deepEqual(listed.property_ids, []);
  assert.equal(listed.rents.length, 7);
  db.prepare('UPDATE price_sets SET addresses=2').run();
  const [single] = (await (await request('/v1/prices?source=' + id)).json()).prices;
  assert.equal(single.several_properties, false);
  assert.deepEqual(single.property_ids, ['lubbock:pearl']);
});
