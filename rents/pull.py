"""Download the stored page behind every current rent, then read its floor plans.

    python3 rents/pull.py WORK

WORK is an empty folder outside this repository. It receives sets.json, bodies/<hash> and read.json.
Needs a wrangler login that can read the collector's database; set WRANGLER to its path if it is not on PATH.
The pages come through worker/operator.mjs, which needs Node and the collector's admin token.
The stored pages are other people's websites: treat them as untrusted data and do not publish them.
"""
import collections, json, os, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import plan_rents
from stored import central_day, registry

WORKER = HERE.parent / 'worker'
COLLECTOR = 'https://field-guide-raw-data.sulayman-bowles.workers.dev'
# The collector keeps a page only when its prices change, so the last page seen may not be stored. The kept one shows the same amounts.
CURRENT = ("SELECT p.source_id, p.last_seen, COALESCE(seen.hash, kept.hash) AS page, p.rents FROM price_sets p "
           "LEFT JOIN bodies seen ON seen.hash = p.last_hash LEFT JOIN bodies kept ON kept.hash = p.body_hash "
           "WHERE p.superseded_at IS NULL AND p.rent_count > 0")

def query(sql):
    done = subprocess.run([os.environ.get('WRANGLER', 'wrangler'), 'd1', 'execute', 'RAW', '--config', 'wrangler.jsonc',
                           '--remote', '--yes', '--json', '--command', sql], cwd=WORKER, capture_output=True, text=True)
    if done.returncode: raise SystemExit(f'wrangler stopped with {done.returncode}: {(done.stderr or done.stdout)[-400:]}')
    return json.loads(done.stdout)[0]['results']

def download(hashes, folder):
    done = subprocess.run(['node', 'operator.mjs', COLLECTOR, 'page-copies', str(folder)], cwd=WORKER,
                          input='\n'.join(hashes), capture_output=True, text=True)
    if done.returncode: raise SystemExit(f'page download stopped with {done.returncode}: {done.stderr[-400:]}')

def main(work):
    bodies = work / 'bodies'; bodies.mkdir(parents=True, exist_ok=True)
    current = query(CURRENT)
    sets = [s for s in current if s['page']]
    (work / 'sets.json').write_text(json.dumps(sets))
    need = {s['page'] for s in sets if not (bodies / s['page']).exists()}
    if need: download(need, bodies)

    sources, out, count = registry(), [], collections.Counter()
    for s in sets:
        source = sources.get(s['source_id'])
        if not source: continue
        kind, plans = plan_rents.read((bodies / s['page']).read_text(encoding='utf-8', errors='replace'))
        out.append({'url': source['url'], 'ids': source['property_ids'], 'checked': central_day(s['last_seen']),
                    'kind': kind, 'plans': plans, 'hash': s['page']})
        count[kind or 'no reader', 'priced' if any(p['rent'] for p in plans) else 'no plan price'] += 1
    (work / 'read.json').write_text(json.dumps(out, indent=1))
    print(f'{len(sets)} of {len(current)} current pages are stored, {len(need)} downloaded')
    for key, n in sorted(count.items()): print(f'  {n:4} {" · ".join(key)}')

if __name__ == '__main__':
    if len(sys.argv) != 2: raise SystemExit(__doc__)
    main(Path(sys.argv[1]).resolve())
