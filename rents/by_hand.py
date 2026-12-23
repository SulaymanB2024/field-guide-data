"""Check the hand-read rents in by_hand.txt against the stored pages.

    python3 -I rents/by_hand.py WORK

Some pages have no floor-plan data a script can read. A person read those, and each line of by_hand.txt says
which amount belongs to which plan. A line is used only while its amount still sits beside its plan on the
latest stored page, so an old line drops out instead of going stale. Writes WORK/by_hand.json.
"""
import html, json, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from stored import central_day, registry

def visible(body):
    body = re.sub(r'(?is)<(script|style|noscript|svg)\b.*?</\1>', ' ', body)
    body = re.sub(r'(?s)<!--.*?-->', ' ', body)
    return html.unescape(re.sub(r'<[^>]+>', ' ', body))

def plain(text):
    text = re.sub(r'(?<=\d),(?=\d{3}(?!\d))', '', text).lower().replace('×', 'x').replace('–', '-')
    return re.sub(r'\s+', ' ', text).strip()

def beside(text, anchor, amount):
    """True when the amount follows its plan's name, or sits near a bare size used as the anchor."""
    back = 230 if re.fullmatch(r'[\d,]+( sf)?', anchor) else 12
    return any(re.search(rf'(?<!\d){amount}(?!\d)', text[max(0, m.start() - back):m.end() + 260])
               for m in re.finditer(r'(?<![\w.])' + re.escape(plain(anchor)), text))

def number(text):
    return None if text == '' else float(text) if '.' in text else int(text)

def check(lines, pages):
    """pages: [(url, property ids, checked, text)]. Returns (records by property, problems)."""
    out, problems, current, text = {}, [], None, ''
    for line in lines:
        line = line.rstrip('\n')
        if not line or line.startswith('#'): continue
        cells = [c.strip() for c in line.lstrip('@').split('|')]
        if line.startswith('@'):
            pid, url, basis, period, start, term = cells
            hits = sorted((p for p in pages if pid in p[1] and url in p[0]), key=lambda p: (p[0] != url, len(p[0])))
            current = None
            if not hits: problems.append(f'no stored page: {pid} {url}'); continue
            source, _, checked, text = hits[0]
            current = out[pid] = {'checked': checked, 'plans': []}
            continue
        if current is None: continue
        name, beds, baths, sqft, rent = cells[:5]
        high = cells[5] if len(cells) > 5 else ''
        anchor = ' | '.join(cells[6:]) or name
        if not all(beside(text, anchor, v) for v in (rent, high) if v) or sqft and not re.search(rf'(?<!\d){sqft}(?!\d)', text):
            problems.append(f'no longer on the page: {pid} {name} {rent}'); continue
        plan = {'name': name, 'beds': number(beds), 'baths': number(baths), 'sqft': number(sqft), 'rent': int(rent),
                'basis': basis, 'period': period, 'starting': start == 's', 'source': source}
        if high: plan['rentHigh'] = int(high)
        if term: plan['term'] = term
        current['plans'].append(plan)
    return {pid: rec for pid, rec in out.items() if rec['plans']}, problems

def main(work):
    sources, pages = registry(), []
    for s in json.loads((work / 'sets.json').read_text()):
        source = sources.get(s['source_id'])
        if source:
            body = (work / 'bodies' / s['last_hash']).read_text(encoding='utf-8', errors='replace')
            pages.append((source['url'], source['property_ids'], central_day(s['last_seen']), plain(visible(body))))
    out, problems = check((HERE / 'by_hand.txt').read_text().splitlines(), pages)
    (work / 'by_hand.json').write_text(json.dumps(out, indent=1, ensure_ascii=False))
    for p in problems: print('skipped,', p)
    print(f"{len(out)} properties, {sum(len(r['plans']) for r in out.values())} plans, {len(problems)} skipped")

if __name__ == '__main__':
    if len(sys.argv) != 2: raise SystemExit(__doc__)
    main(Path(sys.argv[1]).resolve())
