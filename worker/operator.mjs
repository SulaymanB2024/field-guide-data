import {spawnSync} from 'node:child_process';
import {readFile, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {text} from 'node:stream/consumers';
import {setTimeout as delay} from 'node:timers/promises';
import registry from './approved-housing-sources.json' with {type: 'json'};

const [endpoint, action, source, value, ...extra] = process.argv.slice(2);
if (!endpoint || !action) {
  console.error('Usage: node operator.mjs <origin> <action> [source] [value]');
  process.exit(2);
}
const origin = new URL(endpoint);
if ((origin.protocol !== 'https:' && origin.hostname !== '127.0.0.1') || origin.username || origin.password) {
  throw new Error('Use the HTTPS Worker origin or a local 127.0.0.1 development endpoint.');
}

let token = process.env.COLLECTOR_ADMIN_TOKEN;
if (!token && process.platform === 'darwin' &&
  origin.origin === 'https://field-guide-raw-data.sulayman-bowles.workers.dev') {
  const secret = spawnSync('/usr/bin/security', [
    'find-generic-password', '-a', 'field-guide-raw-data', '-s', 'Field Guide Raw Collector', '-w',
  ], {encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 5000});
  if (secret.status === 0) token = secret.stdout.trim();
}
if (!token || token.length < 32) {
  throw new Error('Set COLLECTOR_ADMIN_TOKEN in the calling process or provision the collector credential in Mac Keychain.');
}

async function change(action, params = {}, body, mediaType) {
  const url = new URL('/v1/admin/' + action, origin);
  for (const [name, value] of Object.entries(params)) {
    if (value != null) url.searchParams.set(name, value);
  }
  const headers = new Headers({Authorization: 'Bearer ' + token});
  if (mediaType) headers.set('Content-Type', mediaType);
  for (let attempt = 0; attempt < 10; attempt++) {
    const response = await fetch(url, {method: 'POST', headers, body, redirect: 'error', signal: AbortSignal.timeout(60_000)});
    const result = await response.json();
    if (response.ok) return result;
    if (response.status !== 409 || !result.busy) throw new Error('HTTP ' + response.status + ' ' + JSON.stringify(result));
    await delay(Math.min(8_000, 1000 * (attempt + 1)));
  }
  throw new Error('Collector remained busy.');
}

if (action === 'register') {
  const selectors = [source, value, ...extra].filter(Boolean);
  const matches = (entry, selector) => entry.id === selector || entry.campuses?.includes(selector);
  if (selectors.some(selector => !registry.some(entry => matches(entry, selector)))) {
    throw new Error('Registry contains no matching source or campus for at least one selector.');
  }
  const selected = selectors.length ? registry.filter(entry => selectors.some(selector => matches(entry, selector))) : registry;
  let enrolled = 0;
  for (let offset = 0; offset < selected.length; offset += 100) {
    const result = await change('register', {}, JSON.stringify(selected.slice(offset, offset + 100)), 'application/json');
    enrolled += result.newly_enrolled;
  }
  console.log(JSON.stringify({accepted: selected.length, newly_enrolled: enrolled}));
} else if (action === 'import-manifest') {
  const manifest = JSON.parse(await readFile(source, 'utf8'));
  if (!Array.isArray(manifest) || !manifest.length || manifest.length > 100) {
    throw new Error('Import manifest must contain one to 100 entries.');
  }
  for (const entry of manifest) {
    const {file, media_type, ...params} = entry;
    console.log(JSON.stringify(await change('import', params, await readFile(file), media_type)));
  }
} else if (action === 'import') {
  const [method, observed_at, media_type, publish] = extra;
  console.log(JSON.stringify(await change('import', {source, method, observed_at, publish}, await readFile(value), media_type)));
} else if (action === 'budgets') {
  const params = Object.fromEntries([source, value, ...extra].filter(Boolean).map(pair => pair.split('=')));
  console.log(JSON.stringify(await change('budgets', params)));
} else if (['pause', 'resume', 'interval', 'run-now', 'backfill', 'tick'].includes(action)) {
  const params = {source, minutes: action === 'interval' ? value : undefined, timestamp: action === 'backfill' ? value : undefined};
  console.log(JSON.stringify(await change(action, params)));
} else if (action === 'page-copies') {
  // Reads page hashes from standard input and saves each stored page as <folder>/<hash>.
  const hashes = (await text(process.stdin)).split(/\s+/).filter(Boolean);
  const total = hashes.length;
  await Promise.all(Array.from({length: 6}, async () => {
    for (let hash = hashes.pop(); hash; hash = hashes.pop()) {
      const response = await fetch(new URL('/v1/admin/page/' + hash, origin), {
        headers: {Authorization: 'Bearer ' + token}, redirect: 'error', signal: AbortSignal.timeout(60_000)});
      if (!response.ok) throw new Error('HTTP ' + response.status + ' for page ' + hash);
      await writeFile(join(source, hash), new Uint8Array(await response.arrayBuffer()));
    }
  }));
  console.log(JSON.stringify({saved: total}));
} else if (action === 'move-pages') {
  let after = source ?? '';
  for (let moved = 0; after != null;) {
    const result = await change('move-pages', {after});
    moved += result.moved;
    after = result.next_after;
    console.log(JSON.stringify({moved, after}));
  }
} else {
  throw new Error('Unknown action.');
}
