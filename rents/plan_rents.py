"""Read rents that a stored property page ties to a named floor plan.

Only amounts the page itself attaches to a plan are returned. A plan with no
current price is returned with rent None so callers can tell "not offered now"
from "never read".
"""
import json, re, html
from collections import OrderedDict

def num(v):
    if v is None or isinstance(v, bool): return None
    if isinstance(v, (int, float)): return float(v) if v > 0 else None
    m = re.search(r'\d[\d,]*(?:\.\d+)?', str(v))
    if not m: return None
    n = float(m.group(0).replace(',', ''))
    return n if n > 0 else None

def tidy(s):
    s = html.unescape(re.sub(r'<[^>]+>', ' ', str(s or '')))
    return re.sub(r'\s+', ' ', s).strip()

def plan(name, beds=None, baths=None, sqft=None, sqft_high=None, rent=None, rent_high=None,
         starting=True, basis=None, term=None, available=None, note=None):
    r = lambda v: None if v is None else (int(v) if float(v).is_integer() else round(float(v), 2))
    rent, rent_high = num(rent), num(rent_high)
    if rent and rent_high and rent_high <= rent: rent_high = None
    if num(sqft) and num(sqft_high) and num(sqft_high) <= num(sqft): sqft_high = None
    return dict(name=tidy(name), beds=r(float(beds)) if beds not in (None, '') else None,
                baths=r(float(baths)) if baths not in (None, '') else None,
                sqft=r(num(sqft)), sqftHigh=r(num(sqft_high)), rent=r(rent), rentHigh=r(rent_high),
                starting=starting, basis=basis, term=term, available=available, note=note)

# --- Jonah Digital floor-plan data -------------------------------------------
def jonah(body):
    out = []
    for m in re.finditer(r'<script[^>]*id="jd-fp-data-script-app"[^>]*>(.*?)</script>', body, re.S):
        d = json.loads(m.group(1))
        per_bed = bool(re.search(r'per (?:bed|person|installment)|/ ?(?:bed|person)', json.dumps(d.get('terms') or {}), re.I))
        for f in d.get('floorplans') or []:
            pe = f.get('price_entity') or {}
            adj = pe.get('adjusted') or {}
            low = num(adj.get('low_no_fees')); high = num(adj.get('high_no_fees'))
            if not low and not pe.get('pricingReflectFees'):
                low, high = num(f.get('rent_min')), num(f.get('rent_max'))
            count = f.get('availability_count')
            text = ' '.join(str(x) for x in (adj.get('display'), pe.get('priceDisplay')) if x)
            beds = f.get('bedrooms')
            out.append(plan(f.get('title'), beds if re.fullmatch(r'[\d.]+', str(beds or '')) else (0 if str(beds).lower() == 'studio' else None),
                f.get('bathrooms') if re.fullmatch(r'[\d.]+', str(f.get('bathrooms') or '')) else None,
                f.get('square_feet'), f.get('max_square_feet'), low if count else None, high if count else None,
                basis='per-person' if per_bed or re.search(r'/ ?(?:bed|person)|per (?:bed|person)|installment', text, re.I) else None,
                term=(pe.get('termDisplay') or None), note=f'available:{count}'))
    return 'jonah', out

# --- schema.org ---------------------------------------------------------------
def walk(o):
    if isinstance(o, dict):
        yield o
        for v in o.values(): yield from walk(v)
    elif isinstance(o, list):
        for v in o: yield from walk(v)

def ld(body):
    for m in re.finditer(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', body, re.S | re.I):
        raw = m.group(1).strip()
        for text in (raw, html.unescape(raw), re.sub(r'[\x00-\x1f]+', ' ', raw)):
            try: yield json.loads(text); break
            except ValueError: continue

def kind(o): 
    t = o.get('@type'); return set(t if isinstance(t, list) else [t])

def first(*vals):
    for v in vals:
        if v not in (None, '', [], {}): return v

def offer_price(of):
    """(low, high, monthly) from an Offer / AggregateOffer."""
    if isinstance(of, list):
        got = [offer_price(x) for x in of if isinstance(x, dict)]
        got = [g for g in got if g[0]]
        if not got: return None, None, False
        return min(g[0] for g in got), max((g[1] or g[0]) for g in got), all(g[2] for g in got)
    if not isinstance(of, dict): return None, None, False
    ps = of.get('priceSpecification') or {}
    if isinstance(ps, list): ps = ps[0] if ps else {}
    low = num(first(of.get('lowPrice'), ps.get('minPrice'), of.get('price'), ps.get('price')))
    high = num(first(of.get('highPrice'), ps.get('maxPrice')))
    unit = ' '.join(str(x) for x in (ps.get('unitText'), ps.get('unitCode'), of.get('name'), of.get('unitText')) if x)
    return low, high, bool(re.search(r'\bMON\b|month', unit, re.I))

def schema(body):
    docs = list(ld(body)); nodes = [n for d in docs for n in walk(d)]
    byid = {}
    for n in nodes:
        if n.get('@id') and len(n) > 1: byid.setdefault(n['@id'], n)
    out = []; seen = set()
    def add(item, of):
        fp = item.get('accommodationFloorPlan') if isinstance(item.get('accommodationFloorPlan'), dict) else {}
        size = first(item.get('floorSize'), fp.get('floorSize')) or {}
        if isinstance(size, list): size = size[0]
        stock = str((of[0] if isinstance(of, list) and of else of or {}).get('availability', '')) if of else ''
        low, high, monthly = offer_price(of)
        if re.search(r'OutOfStock|SoldOut|Discontinued', stock): low = high = None
        def cnt(v): 
            if isinstance(v, dict): v = v.get('value')
            return v if re.fullmatch(r'[\d.]+', str(v if v is not None else '')) else None
        nm = first(item.get('name'), fp.get('name'))
        if not nm: return
        beds = cnt(first(item.get('numberOfBedrooms'), item.get('numberOfRooms'), fp.get('numberOfBedrooms')))
        baths = cnt(first(item.get('numberOfBathroomsTotal'), item.get('numberOfFullBathrooms'), fp.get('numberOfBathroomsTotal'), fp.get('numberOfFullBathrooms')))
        p = plan(nm, beds, baths, size.get('value') or size.get('minValue'), size.get('maxValue'), low, high, note=('monthly' if monthly else 'period?') if low else None)
        key = (p['name'], p['beds'], p['baths'], p['sqft'], p['rent'], p['rentHigh'])
        if key in seen: return
        seen.add(key); out.append(p)
    for n in nodes:
        k = kind(n)
        if 'Offer' in k and isinstance(n.get('itemOffered'), dict):
            it = n['itemOffered']; it = {**byid.get(it.get('@id'), {}), **it}
            if kind(it) & {'Apartment', 'FloorPlan', 'Accommodation', 'House', 'SingleFamilyResidence'} or it.get('numberOfBedrooms') is not None: add(it, n)
        elif k & {'FloorPlan', 'Apartment'} and n.get('offers'): add(n, n['offers'])
    return 'schema', out

# --- UNT off-campus listings ---------------------------------------------------
def unt(body):
    out = []
    i = body.find('id="rate-plans"')
    if i < 0: return 'unt', out
    seg = body[i:]
    hdr = tidy(seg[:seg.find('accordion-content-row div-5 data')])
    for m in re.finditer(r'accordion-content-row div-5 data"([^>]*)>(.*?)(?=accordion-content-row div-5 data"|id="[a-z-]+" class="accordion|class="modal-content")', seg, re.S):
        cells = [tidy(c) for c in re.findall(r'<div[^>]*>(.*?)</div>', m.group(2), re.S)]
        if len(cells) < 4: continue
        attrs = dict(re.findall(r'data-(\w+)="([^"]*)"', m.group(1)))
        rate = cells[1]
        amts = [num(x) for x in re.findall(r'\$ ?([\d,]+(?:\.\d+)?)', rate)]
        basis = 'per-person' if re.search(r'/ ?(?:Bed|Person)|per (?:bed|person)', rate, re.I) else 'per-unit' if re.search(r'/ ?Unit|per unit|/ ?Apartment', rate, re.I) else None
        sq = re.search(r'([\d,]+)(?:\s*-\s*([\d,]+))?\s*Sq', cells[2]); nm = cells[2].split('/')[-1].strip() if '/' in cells[2] else ''
        out.append(plan(nm or cells[0], attrs.get('beds') if re.fullmatch(r'[\d.]+', attrs.get('beds', '')) else None, attrs.get('baths') if re.fullmatch(r'[\d.]+', attrs.get('baths', '')) else None,
            sq and sq.group(1), sq and sq.group(2), amts[0] if amts else None, amts[1] if len(amts) > 1 else None, starting=False, basis=basis, available=cells[3], note=f'{rate} | {hdr[-80:]}'))
    return 'unt', out

# --- Entrata student floor-plan cards ------------------------------------------
def entrata(body):
    out = []
    body = re.sub(r'\s+', ' ', body)
    parts = re.split(r'(?=data-eptracking=\'\{ ?"bedroom")', body)
    for seg in parts[1:]:
        ep = re.match(r'data-eptracking=\'\{ ?"bedroom" ?: ?"([^"]*)" ?, ?"bathroom" ?: ?"([^"]*)"', seg)
        nm = re.search(r'aria-label="See (?:more|floor plan) details - ([^"]+)"', seg[:900], re.I)
        if not ep or not nm: continue
        for o in re.finditer(r'student-available-container"[^>]*data-space-id="(\d+)">(.*?)(?=student-available-container"|$)', seg, re.S):
            space = re.search(r'<p>(.*?)</p>', o.group(2), re.S)
            amt = re.search(r'fee-transparency-text">\s*([^<]*)<', o.group(2)) or re.search(r'right-aligned rent">(.*?)</div>', o.group(2), re.S)
            a = [num(x) for x in re.findall(r'\$ ?([\d,]+(?:\.\d+)?)', tidy(amt.group(1)) if amt else '')]
            b = ep.group(1); beds = 0 if 'studio' in b.lower() else (re.search(r'\d+', b) or [None])[0]
            out.append(plan(nm.group(1), beds, (re.search(r'[\d.]+', ep.group(2)) or [None])[0], None, None, a[0] if a else None, a[1] if len(a) > 1 else None,
                       starting=False, basis='per-person', note='space:' + tidy(space.group(1) if space else '')))
    return 'entrata', out

READERS = (jonah, unt, entrata, schema)
def read(body):
    for fn in READERS:
        try: k, rows = fn(body)
        except Exception as e: k, rows = fn.__name__ + '!' + repr(e)[:80], []
        if rows: return k, rows
        if '!' in k: return k, rows
    return None, []
