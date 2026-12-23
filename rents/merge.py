"""Put the rents read from stored pages into one guide's rent files.

    python3 -I rents/merge.py WORK GUIDE GUIDE_REPO [--write]

Without --write it only prints what would change. Run pull.py and by_hand.py first.
Rows the guide checked on the same day or later are never replaced. Same-site rows checked earlier are
replaced by the newer read of that site; rows from other sites stay unless listed in OTHER_SITE_OUT.
The tables below hold decisions made while reading the pages on December 22, 2026.
"""
import collections, json, re, sys
from pathlib import Path
from urllib.parse import urlparse

if len(sys.argv) < 4: raise SystemExit(__doc__)
WORK, GUIDE, REPO = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
WRITE = '--write' in sys.argv

SKIP = {  # guide already holds something newer, richer or same-day
    'lubbock:centre-suites-at-overton-park', 'sanmarcos:avelyn-san-marcos', 'sanmarcos:sendero-trace',
    'orlando:hawthorne-groves', 'orlando:parkside-at-avalon-park',
    'sanmarcos:915-917-sagewood-trail'}  # $1,599 on the operator's "available now" page; the stored page is last August's $1,800
DROP = {  # (property, plan name regex): income-restricted programmes, stale terms, implausible or fee-inclusive rows
    'denton:the-beverley': r'-PFC$', 'denton:elan-denton': r'\.P\d\d$', 'denton:starlite-denton': r'^B2$',
    'denton:university-place-denton': r'^A2$',
    'sanmarcos:union-san-marcos#schema': r'.', }
PER_PERSON = {'orlando:vale-east', 'westlafayette:chauncey-square', 'sanmarcos:union-san-marcos'}
PER_BEDROOM = {'sanmarcos:cheatham-street-flats', 'collegestation:university-heights'}
INSTALLMENT = {'sanmarcos:union-san-marcos'}
KEEP_UNREAD = {  # the page read lists only some plans, so plans it does not mention keep their earlier row
    'collegestation:flats-on-12', 'collegestation:the-lofts', 'collegestation:rev', 'lubbock:the-collective-at-lubbock'}
OTHER_SITE_OUT = {  # older rows from another site for a plan the operator now prices itself
    'collegestation:207-lynn-townhomes': r'.', 'collegestation:charleston': r'.', 'collegestation:crossing-place': r'.',
    'collegestation:pershing-pointe-villas': r'.', 'collegestation:tabor-road-apartments': r'^4 Bed',
    'collegestation:holik-square': r'^[12] Bedroom / 1 Bath', 'collegestation:hunters-point': r'^[12] Bedroom ·',
    'collegestation:the-lofts': r'^(A1|B1|C1) ·|^(A2|B[2356]|D[12]) · \dx', 'collegestation:wolf-creek-condos': r'Aransas|Bandera|Comal|3X3'}
RENAME = {'collegestation:wolf-creek-condos': {'Comal': '2X2 Condo Comal', 'Bandara': '2X2 Condo Bandera', 'Aransas': '2X2 Condo Aransas', 'Condo': '3X3 Condo'}}
TERM = {'collegestation:ever-college-station': 'Fall 2027', 'collegestation:university-heights': 'Fall 2027', 'sanmarcos:union-san-marcos': None}
TITLES = {  # the page shows each drawing directly above its plan name
    'sanmarcos:the-summit-apartments': {f'FLOOR PLANTS-0{i}.png': n for i, n in enumerate(('A1', 'A2', 'A3', 'B1', 'B2'), 1)}}

WORDS = {'one': '1', 'two': '2', 'three': '3', 'four': '4', 'five': '5'}
def norm(t):
    t = re.sub(r'\s*-\s*(studio|\d bedroom) floor ?plan layout.*$', '', str(t or ''), flags=re.I)
    t = re.sub(r'^the\s+', '', t, flags=re.I)
    t = re.sub(r'\b(one|two|three|four|five)\b', lambda m: WORDS[m[1]], t.lower())
    t = re.sub(r'(\d)\s*[x×]\s*(\d)', r'\1 bed \2 bath', t)
    t = re.sub(r'\b(bedrooms?|beds?|br|bd)\b|(?<=\d)(bedrooms?|beds?|br|bd)\b', 'bed', t)
    t = re.sub(r'\b(bathrooms?|baths?|ba)\b|(?<=\d)(bathrooms?|baths?|ba)\b', 'bath', t)
    t = re.sub(r'\b(apartments?|floor ?plans?|diagram|plan)\b', '', t)
    return re.sub(r'[^\w.]+', '', t).replace('.0', '')
def card_beds(q):
    if q.get('beds') is not None: return q['beds']
    n = norm(q.get('title'))
    m = re.match(r'(\d)bed', n)
    return int(m[1]) if m else 0 if re.match(r'studio|efficiency', n) else None
def card_sqft(q):
    m = re.search(r'([\d,]{3,6})\s*(?:sq|sf)', str(q.get('title') or ''), re.I)
    return q.get('sqft') or (int(m[1].replace(',', '')) if m else None)
SAME_OPERATOR = {'jti.appfolio.com': 'lbkapts.com'}  # an operator's own portal lists the same units as its site
def site(u):
    host = urlparse(u or '').netloc.lower().split(':')[0]
    return SAME_OPERATOR.get(host) or '.'.join(host.split('.')[-2:])
def segs(label):
    parts = [label, *label.split(' · ')]
    parts += [re.sub(r'\(.*?\)', '', x) for x in parts] + [x.rsplit(' - ', 1)[1] for x in parts if re.match(r'\d ?BR.* - ', x)]
    return {norm(x) for x in parts} - {''}
def size(label):
    m = re.search(r'([\d,]+) sq ft', label)
    return int(m[1].replace(',', '')) if m else None
nobath = lambda t: re.sub(r'[\d.]+bath', '', norm(t))

def label_of(p):
    name = re.sub(r'\s+', ' ', p['name']).strip()
    named = re.search(r'\d\s*(?:bed|br\b|bd\b|bedroom|x\s*\d)|studio|efficiency', name, re.I)
    bits = []
    if not named:
        if p.get('beds') is not None: bits.append('Studio' if p['beds'] == 0 else f"{p['beds']} bed")
        if p.get('baths') is not None: bits.append(f"{p['baths']:g} bath")
    if p.get('sqft'): bits.append(f"{round(p['sqft']):,} sq ft")
    return name + ''.join(' · ' + b for b in bits if b.lower() not in name.lower())

def machine():
    out = {}
    for x in json.loads((WORK/'read.json').read_text()):
        plans = [p for p in x['plans'] if p.get('rent')]
        for pid in x['ids']:
            if not plans or not pid.startswith(GUIDE + ':'): continue
            drop = DROP.get(pid + '#' + x['kind']) or DROP.get(pid)
            rows, seen = [], set()
            for p in plans:
                if drop and re.search(drop, p['name']): continue
                name = re.sub(r'\s*–\s*University Heights$', '', p['name'].strip()).replace('Flat- Phase', 'Flat - Phase')
                note = p.get('note') or ''
                if 'Full 2 Bedroom' in note: continue
                beds, baths = p.get('beds'), p.get('baths')
                if name == 'Efficiency': beds = 0
                if pid == 'westlafayette:chauncey-square':
                    baths = None if beds == 1 else baths
                if x['kind'] == 'entrata' and pid == 'sanmarcos:villagio':
                    kind = note.replace('space:', '').split('/')[0].strip()
                    name = f"{name} · {kind.lower()}"
                basis = ('per-person' if pid in PER_PERSON else 'per-bedroom' if pid in PER_BEDROOM
                         else p.get('basis') or ('per-unit' if x['kind'] in ('schema', 'jonah') else None))
                if not basis: raise SystemExit(f'no basis: {pid} {name}')
                period = 'installment' if pid in INSTALLMENT or (x['kind'] == 'entrata' and 'installment' in (p.get('period') or note)) else 'month'
                row = {'name': name, 'beds': beds, 'baths': baths, 'sqft': p.get('sqft'), 'rent': p['rent'], 'rentHigh': None,
                       'basis': basis, 'period': period, 'starting': bool(p.get('starting')), 'source': x['url'].split('?')[0]}
                if pid == 'sanmarcos:union-san-marcos': row['starting'] = False
                if pid == 'orlando:bella-nova-jubilee-park':
                    row.update(starting=False, rentHigh=p.get('rentHigh'), term=p['term'].replace('months', 'month lease'), scope='base rent')
                key = (norm(name), p['rent'], p.get('sqft'))
                if key in seen: continue
                seen.add(key); rows.append(row)
            if rows and (pid not in out or x['checked'] > out[pid]['checked'] or len(rows) > len(out[pid]['plans'])):
                out[pid] = {'checked': x['checked'], 'plans': rows}
    return out

new = machine()
for pid, rec in json.loads((WORK/'by_hand.json').read_text()).items():
    if pid.startswith(GUIDE + ':'): new[pid] = {'checked': rec['checked'], 'plans': rec['plans'], 'by_hand': True}
rents_file = REPO/'data/advertised-rents.json'
rents = json.loads(rents_file.read_text()) if rents_file.exists() else {}
media_file = REPO/'data/media.json'
media = json.loads(media_file.read_text()) if media_file.exists() and media_file.stat().st_size else None
places = {p['id']: p for p in media['places']} if media else {}
stats = collections.Counter()

for pid in sorted(new):
    if pid in SKIP: print(f'-- {pid}: kept as is'); continue
    slug, rec = pid.split(':', 1)[1], new[pid]
    checked, plans = rec['checked'], rec['plans']
    old = rents.get(slug, [])
    sites = {site(p['source']) for p in plans}
    if any(site(o['source']) in sites and o['checked'] >= checked for o in old):
        print(f'-- {pid}: guide has {max(o["checked"] for o in old)}, stored {checked}: kept as is'); stats['kept'] += 1; continue
    for p in plans:
        p['name'] = RENAME.get(pid, {}).get(p['name'], p['name'])
        if pid in TERM: p['term'] = TERM[pid]
    gone = [o for o in old if site(o['source']) in sites or pid in OTHER_SITE_OUT and re.search(OTHER_SITE_OUT[pid], o['label'])]
    kept = [o for o in old if o not in gone]
    if pid in KEEP_UNREAD:
        names = {norm(p['name']) for p in plans}
        unread = [o for o in gone if not names & segs(o['label']) and site(o['source']) in sites]
        kept += unread; gone = [o for o in gone if o not in unread]
    offers, prevs = [], {}
    for p in plans:
        twin = any(norm(q['name']) == norm(p['name']) and q.get('sqft') != p.get('sqft') for q in plans)  # same name, another size
        fits = lambda o: not twin or size(o['label']) == (round(p['sqft']) if p.get('sqft') else None)
        hits = sorted((o for o in gone if norm(p['name']) in segs(o['label'])), key=lambda o: (fits(o), o['amount'] == p['rent'], len(o['label'])))
        prev = hits[-1] if hits else None
        label = prev['label'] if prev and fits(prev) and ('sq ft' in prev['label'] or not p.get('sqft')) else label_of(p)
        o = {'label': label, 'amount': p['rent'], 'basis': p['basis'], 'period': p['period'],
             'starting': bool(p.get('starting')), 'checked': checked, 'source': p['source']}
        if p.get('rentHigh') and p['rentHigh'] > p['rent'] and not o['starting']: o['amountHigh'] = p['rentHigh']
        for k in ('term', 'scope'):
            if p.get(k): o[k] = p[k]
        if prev and prev['amount'] == p['rent']:
            for k in (() if pid in TERM else ('term',)) + ('scope', 'note', 'availableFrom', 'start', 'end', 'months'):
                if prev.get(k) and k not in o and not (k == 'end' and prev[k] < checked): o[k] = prev[k]
        k2 = lambda r: (r['label'], r['amount'], r.get('amountHigh'), r['basis'], r['period'], r['starting'], r.get('term'), r.get('availableFrom'), r.get('start'), r.get('end'))
        if k2(o) not in {k2(x) for x in offers}: offers.append(o)
        prevs[id(o)] = {h['label']: h['amount'] for h in hits}
    was = {o['label']: o['amount'] for o in gone}
    print(f"== {pid} {checked}{' (hand-read)' if rec.get('by_hand') else ''}: {len(old)} -> {len(kept) + len(offers)}")
    for o in offers:
        hits = prevs.get(id(o), {})
        b = o['amount'] if o['amount'] in hits.values() else next(iter(hits.values()), None)
        for l in hits: was.pop(l, None)
        mark = 'same' if b == o['amount'] else f'was {b}' if b else 'new'
        print(f"     {mark:9} {o['label']} | {'from ' if o['starting'] else ''}{o['amount']}{'-' + str(o['amountHigh']) if o.get('amountHigh') else ''} {o['basis'][4:]} {o['period']} {o.get('term') or ''}")
        stats[mark.split()[0]] += 1
    for l, a in was.items(): print(f'     dropped   {l} | {a}'); stats['dropped'] += 1
    for o in kept: print(f"     other     {o['label']} | {o['amount']} {o['basis'][4:]} {o['checked']} {o['source'][:70]}")
    rents[slug] = kept + offers
    stats['properties'] += 1; stats['first rents'] += not old
    place = places.get(slug)
    if not place or not place.get('plans'): continue
    used, misses = set(), []
    if pid == 'sanmarcos:flatz-512':  # titles were stored as raw JSON, with one size on every card
        for q in place['plans']:
            m = re.search(r'(Studio|\d Bedrooms?) \(?(\d{3,4})', q['title'])
            q['title'], q['sqft'] = f'{m[1]} {m[2]}', int(m[2])
    for q in place['plans']: q['title'] = TITLES.get(pid, {}).get(q.get('title'), q.get('title'))
    def price(q, p, starting=None):
        used.add(id(q))
        if q.get('rent') != p['rent']: print(f"     card      {q['title'][:60]}: {q.get('rent')} -> {p['rent']}   ({p['name']})")
        for k in ('rent', 'rentHigh', 'rentBasis', 'rentStarting', 'rentPeriod', 'rentTerm', 'rentStatus'): q.pop(k, None)
        q.update(rent=p['rent'], rentBasis=p['basis'], rentStarting=bool(p.get('starting') if starting is None else starting), rentPeriod=p['period'], rentChecked=checked)
        if p.get('rentHigh') and not q['rentStarting']: q['rentHigh'] = p['rentHigh']
        if p.get('term'): q['rentTerm'] = p['term']
        stats['cards priced'] += 1
    free = lambda: [q for q in place['plans'] if id(q) not in used and '(full unit)' not in str(q.get('title'))]
    todo = []
    for p in plans:
        t = [q for q in free() if norm(q.get('title')) == norm(p['name'])] or []
        t += [q for q in free() if q not in t and norm(p['name']) in segs(str(q.get('title') or ''))]
        for q in t: price(q, p)
        if not t: todo.append(p)
    for p in todo:
        same = [q for q in free() if p.get('beds') is not None and card_beds(q) == p['beds']]
        twins = [r for r in plans if r.get('beds') == p.get('beds')]
        alike = [r for r in twins if (r.get('baths'), r.get('sqft')) == (p.get('baths'), p.get('sqft'))]
        t = [q for q in same if nobath(q.get('title')) == nobath(p['name'])]
        code = re.match(r'[A-Z]{1,2}\d+\w*(?= )', p['name'])
        if len(t) != 1 and code: t = [q for q in free() if str(q.get('title')).strip() == code[0]]
        if len(t) != 1: t = [q for q in same if p.get('sqft') and card_sqft(q) == p['sqft']] if len(alike) == 1 else []
        if len(t) != 1 and len(same) == len(twins) == 1 and (not card_sqft(same[0]) or not p.get('sqft')): t = same
        if len(t) != 1 and len(same) == 1 and same[0].get('baths') == p.get('baths') and len(alike) > 1 and not p.get('sqft') and min(alike, key=lambda r: r['rent']) is p:
            print('     lowest of', len(alike), 'choices'); price(same[0], p, True); continue
        if len(t) == 1: print('     loose', end=''); price(t[0], p)
        else: misses.append(f"{p['name']} [{p.get('beds')}/{p.get('baths')}/{p.get('sqft')}]")
    if misses:
        print('     no card for: ' + '; '.join(misses))
        print('       cards left: ' + '; '.join(f"{str(q.get('title'))[:60]} [{q.get('beds')}/{q.get('baths')}/{q.get('sqft')}]" for q in free()))
    names = {n for o in kept for n in segs(o['label'])}
    for q in free():
        if q.get('rent') and q.get('rentStatus') != 'prior':
            if segs(q['title']) & names: print(f"     card kept {q['title']}: {q['rent']} {q.get('rentChecked')}")
            else: q['rentStatus'] = 'prior'; print(f"     card hid  {q['title']}: {q['rent']} {q.get('rentChecked')} {str(q.get('officialSource'))[:60]}"); stats['cards hidden'] += 1
print(dict(stats))
if WRITE:
    dump = lambda f, d: f.write_text(json.dumps(d, indent=2, ensure_ascii=False) + '\n')
    dump(rents_file, rents)
    if media: dump(media_file, media)
