export const responseLimit = 1_500_000;
const requestTimeLimit = 12_000;
export const originHost = hostname => hostname.replace(/^www\./, '');
export const accFloorplanFormat = 'json-acc-floorplans';
const redirectStatuses = new Set([301, 302, 303, 307, 308]);

function allowed(url, source, archiveTime) {
  if (url.protocol !== 'https:' || url.port || url.username || url.password || url.hash) return false;
  if (archiveTime) {
    return url.origin === 'https://web.archive.org' &&
      /^\/web\/\d{14}id_\//.test(url.pathname) &&
      url.href.replace(/^https:\/\/web\.archive\.org\/web\/\d{14}id_\//, '') === source.url;
  }
  if (/(?:^|\/)(?:login|signin|wp-admin|oauth|captcha)(?:\/|$)/i.test(url.pathname)) return false;
  const initial = new URL(source.url);
  return originHost(url.hostname) === originHost(initial.hostname) ||
    source.redirectHosts?.includes(url.hostname);
}

export async function boundedBody(response, limit) {
  if (!response.body) return {bytes: new Uint8Array(), complete: true};
  const reader = response.body.getReader();
  const chunks = [];
  let size = 0;
  let complete = false;
  let detail = null;
  try {
    for (;;) {
      const {done, value} = await reader.read();
      if (done) {
        complete = true;
        break;
      }
      const readable = Math.min(value.length, limit - size);
      if (readable > 0) {
        chunks.push(value.subarray(0, readable));
        size += readable;
      }
      if (readable < value.length) {
        detail = 'body_limit';
        break;
      }
    }
  } catch {
    detail = 'body_stream_error';
  } finally {
    if (!complete) await reader.cancel().catch(() => {});
  }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.length;
  }
  return {bytes, complete, detail};
}

function validAccFloorplans(bytes, url) {
  try {
    const list = JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(bytes));
    return String(list?.FloorplanListID) === new URL(url).pathname.split('/').at(-1) &&
      Array.isArray(list.Terms) && list.Terms.every(term => Array.isArray(term?.Attributes));
  } catch {
    return false;
  }
}

function outcome(response, body, source, didValidate) {
  if (response.status === 304) return didValidate ? 'unchanged' : 'unexpected_304';
  if (response.status === 429) return 'rate_limited';
  // Every request accepts */*, so 406 is a refusal and not a format mismatch.
  if ([401, 403, 406, 407, 451].includes(response.status)) return 'access_denied';
  if (response.status === 404 || response.status === 410) return 'not_found';
  if (!response.ok) return 'http_error';
  if (response.status === 206) return 'partial_response';
  const tail = new TextDecoder().decode(body.bytes.subarray(0, 4096)).trimStart();
  if (response.headers.get('cf-mitigated') === 'challenge' ||
    /<title>\s*(?:just a moment|access denied|verify you are human|attention required)/i.test(tail)) {
    return 'challenge';
  }
  if (source.format?.startsWith('json') && !/^[{\[]/.test(tail)) return 'unexpected_format';
  if (!body.complete) return 'partial';
  if (source.format === accFloorplanFormat && !validAccFloorplans(body.bytes, source.url)) return 'unexpected_format';
  return body.bytes.length ? 'captured' : 'empty';
}

const header = (response, name) => response.headers.get(name)?.slice(0, 512) ?? null;

export async function capture(source, {archiveTime, state, budget, admitRequest, send = fetch}) {
  const requestedUrl = archiveTime
    ? `https://web.archive.org/web/${archiveTime}id_/${source.url}`
    : source.url;
  const evidence = {requestedUrl, redirects: [], archiveTime};
  const visitedHosts = new Set();
  const signal = AbortSignal.timeout(requestTimeLimit);
  let url = new URL(requestedUrl);

  for (let hop = 0; hop <= 3; hop++) {
    if (!allowed(url, source, archiveTime)) {
      return {...evidence, outcome: 'redirect_not_allowed', detail: 'curated origin or archive path mismatch'};
    }
    const hostname = originHost(url.hostname);
    const permitted = await admitRequest(hostname, visitedHosts.has(hostname));
    if (!permitted) return {...evidence, outcome: 'deferred', detail: 'host pacing or daily request ceiling'};
    visitedHosts.add(hostname);

    const headers = new Headers({
      'User-Agent': 'FieldGuideRawData/1.0 (+https://github.com/SulaymanB2024/field-guide-data)',
      Accept: source.format?.startsWith('json')
        ? 'application/json, */*;q=0.5'
        : 'text/html,application/json,text/plain,application/pdf,*/*;q=0.5',
    });
    const validations = source.format !== accFloorplanFormat && !archiveTime &&
      url.href === state?.active_url && state.good_capture;
    if (validations && state.etag) headers.set('If-None-Match', state.etag);
    if (validations && state.last_modified) headers.set('If-Modified-Since', state.last_modified);
    const didValidate = headers.has('If-None-Match') || headers.has('If-Modified-Since');

    let response;
    try {
      response = await send(url.href, {redirect: 'manual', headers, signal});
    } catch {
      return {...evidence, finalUrl: url.href, outcome: 'fetch_error',
        detail: signal.aborted ? 'request_timeout' : 'transport_error'};
    }

    Object.assign(evidence, {
      finalUrl: url.href, httpStatus: response.status, contentType: header(response, 'content-type'),
      etag: header(response, 'etag'), lastModified: header(response, 'last-modified'),
      retryAfter: header(response, 'retry-after'), originDate: header(response, 'date'),
      contentLength: header(response, 'content-length'), contentRange: header(response, 'content-range'),
    });
    if (redirectStatuses.has(response.status) && response.headers.has('Location')) {
      await response.body?.cancel().catch(() => {});
      evidence.redirects.push({url: url.href, status: response.status});
      if (hop === 3) return {...evidence, outcome: 'redirect_limit'};
      try {
        url = new URL(response.headers.get('Location'), url);
      } catch {
        return {...evidence, outcome: 'invalid_redirect'};
      }
      continue;
    }

    if (archiveTime) evidence.archiveTime = url.pathname.match(/^\/web\/(\d{14})id_\//)?.[1] ?? archiveTime;
    const body = await boundedBody(response, Math.min(budget, responseLimit));
    const result = outcome(response, body, source, didValidate);
    if (result === 'unchanged') {
      return {...evidence, outcome: result, complete: true, bodyHash: state.good_capture};
    }

    const bytes = body.bytes;
    const bodyHash = bytes.length ? await hashBytes(bytes) : null;
    let downloadAllowed = false;
    if (source.publicData && source.format !== accFloorplanFormat && !archiveTime && result === 'captured') {
      try {
        JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(bytes));
        downloadAllowed = true;
      } catch {
        downloadAllowed = false;
      }
    }
    return {...evidence, outcome: result, complete: body.complete && response.status !== 206,
      detail: body.detail, bodyHash, bytes, downloadAllowed};
  }
}

export async function hashBytes(bytes) {
  const hash = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('');
}

export const answered = result => ['captured', 'unchanged', 'partial', 'partial_response'].includes(result.outcome);

export function nextDue(now, source, result, failures) {
  const minute = 60_000;
  if (result.outcome === 'deferred') return now + 5 * minute;
  if (answered(result)) return now + source.minutes * minute;
  const raw = result.retryAfter;
  const retry = raw && /^\d+$/.test(raw) ? now + Number(raw) * 1000 : Date.parse(raw);
  const floor = ['access_denied', 'challenge', 'not_found'].includes(result.outcome) ? 1440 : 15;
  // Doubles from 15 minutes, passes a day after eight failures and settles at one check a week.
  const backoff = Math.max(floor, Math.min(7 * 1440, 15 * 2 ** Math.min(failures - 1, 10)));
  return Math.max(now + backoff * minute, Number.isFinite(retry) ? retry : 0);
}
