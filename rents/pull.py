"""Download the stored page behind every current rent, then read its floor plans.

    python3 rents/pull.py WORK

WORK is an empty folder outside this repository. It receives sets.json, bodies/<hash> and read.json.
Needs a wrangler login that can read the collector's database; set WRANGLER to its path if it is not on PATH.
The stored pages are other people's websites: treat them as untrusted data and do not publish them.
"""
import collections, gzip, json, os, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import plan_rents
from stored import central_day, registry

WORKER = HERE.parent / 'worker'
CURRENT = ("SELECT p.source_id, p.last_seen, p.last_hash, p.rents, b.storage_bytes FROM price_sets p "
           "JOIN bodies b ON b.hash = p.last_hash WHERE p.superseded_at IS NULL AND p.rent_count > 0")

def query(sql):
    done = subprocess.run([os.environ.get('WRANGLER', 'wrangler'), 'd1', 'execute', 'RAW', '--config', 'wrangler.jsonc',
                           '--remote', '--yes', '--json', '--command', sql], cwd=WORKER, capture_output=True, text=True)
    if done.returncode: raise SystemExit(f'wrangler stopped with {done.returncode}: {(done.stderr or done.stdout)[-400:]}')
    return json.loads(done.stdout)[0]['results']

def batches(rows, most=1_500_000, count=40):
    batch, size = [], 0
    for hash_, stored in rows.items():
        if batch and (size + stored > most or len(batch) >= count):
            yield batch
            batch, size = [], 0
        batch.append(hash_); size += stored
    if batch: yield batch

def main(work):
    bodies = work / 'bodies'; bodies.mkdir(parents=True, exist_ok=True)
    sets = query(CURRENT)
    (work / 'sets.json').write_text(json.dumps(sets))
    need = {s['last_hash']: s['storage_bytes'] for s in sets if not (bodies / s['last_hash']).exists()}
    def fetch(batch):
        names = ','.join(f"'{h}'" for h in batch)
        for row in query(f'SELECT hash, encoding, hex(data) AS data FROM bodies WHERE hash IN ({names})'):
            data = bytes.fromhex(row['data'])
            (bodies / row['hash']).write_bytes(gzip.decompress(data) if row['encoding'] == 'gzip' else data)
    with ThreadPoolExecutor(3) as pool: list(pool.map(fetch, batches(need)))

    sources, out, count = registry(), [], collections.Counter()
    for s in sets:
        source = sources.get(s['source_id'])
        if not source: continue
        kind, plans = plan_rents.read((bodies / s['last_hash']).read_text(encoding='utf-8', errors='replace'))
        out.append({'url': source['url'], 'ids': source['property_ids'], 'checked': central_day(s['last_seen']),
                    'kind': kind, 'plans': plans, 'hash': s['last_hash']})
        count[kind or 'no reader', 'priced' if any(p['rent'] for p in plans) else 'no plan price'] += 1
    (work / 'read.json').write_text(json.dumps(out, indent=1))
    print(f'{len(sets)} pages, {len(need)} downloaded')
    for key, n in sorted(count.items()): print(f'  {n:4} {" · ".join(key)}')

if __name__ == '__main__':
    if len(sys.argv) != 2: raise SystemExit(__doc__)
    main(Path(sys.argv[1]).resolve())
