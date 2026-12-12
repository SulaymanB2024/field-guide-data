"""Replay narrowly recognized public rental listings from retained text only."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from urllib.parse import urlsplit

from scraper_index import IndexedText
from scraper_service import STATE

VERSION = sha256(Path(__file__).read_bytes()).hexdigest()[:20]
MAX_BYTES = 4 * 1024 * 1024
# Only observed property publishers. A URL shape alone is not a registration.
PROPERTIES = frozenset("""
700river.com alexanwaterloo.com thegroveaptsatx.com ashtoninaustin.com avelynsanmarcos.com azullakeshore.com
bellanovaatjubileepark.com birchwaydenton.com crosstownatx.com districtatsoco.com
elandenton.com fifteen12bryanapts.com flatz512.com futuranonacove.com haus5350.com
hawthornegrovesapts.com livethemerriman.com livezoey.com olteraatx.com
parcsidetownhomes.com parksideatavalonpark.com residencesatrubi.com
senderoliving.com sonderyaustin.com thebeverleydenton.com thebouldinaustin.com
thelolaaustin.com urbaneastatx.com villageateastriverside.com villagesdomain.com
vistaatrayzorranch.com waterlooflats.com
""".split())
MANAGERS = frozenset(x + '.appfolio.com' for x in """
aggielandproperties arborpm assetdenton athomeprop bristileproperties cgd
cottagepointapts dannheimr gibsonprop highenterprises jti minnixpm originalgroup
pghnexus precisionpropertymanagement rainieratx ram rentlbk smtxmanagement
texanproperties twincitypropmgmt utpmt
""".split())

UNIT = re.compile(r"/floorplans/unit-[a-f0-9]{32}/")
PLAN = re.compile(r"/floorplans/(?!unit-)[a-zA-Z0-9_][a-zA-Z0-9_-]{0,100}/")
LISTING = re.compile(r"/listings/detail/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
USD = r"\$(?:[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2}|[1-9][0-9]{0,6})(?:\.[0-9]{2})?"
SPAN = rf"{USD}(?: - {USD})?"
NUMBER = r"#[A-Za-z0-9-]{1,18}"
DATE = r"(?:Now|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) [0-3][0-9])"
SIZE = r"(?P<area>[1-9][0-9]{1,4}) sq\. ft\."
FLOOR = r"(?: Building (?P<building>[A-Za-z0-9-]{1,12}))?(?: Floor (?P<floor>[0-9]{1,3}|B))?"
MONTHLY = (rf"(?P<display>{SPAN}) /mo\*(?: (?P<months>[1-9][0-9]?) months?)?"
           rf" (?P<base>{USD}) Base Rent")
OFFER = rf"(?:{MONTHLY}|Base Rent (?P<base_only>{USD})|Starting at (?P<minimum>{USD})(?: (?P<term>[1-9][0-9]?) months?)?)"
DETAIL = re.compile(
    rf"(?<!\S)(?P<unit>{NUMBER}) (?P<beds>Studio|[1-9][0-9]? bed) (?P<baths>[1-9][0-9]?(?:\.5)?) bath "
    rf"(?:(?P<feature>Penthouse|Study|Den) )?{SIZE} (?:(?P<qualification>Find out if you qualify|Call For Information on Our Essential Housing Program) )?"
    rf"Floor(?:plan| Plan) (?P<plan>[A-Za-z0-9][A-Za-z0-9. +/\-&()]{{0,74}}?){FLOOR}"
    rf" Available (?P<available>{DATE}) {OFFER}(?=\s|$)"
)
CARD = re.compile(
    rf"(?<!\S)(?P<unit>{NUMBER}){FLOOR} {SIZE} {OFFER} Available (?P<available>{DATE})(?=\s|$)"
)
HEADER = re.compile(
    rf"(?<!\S)BED / BATH (?P<beds>Studio|[1-9][0-9]? bd) / (?P<baths>[0-9]{{1,2}}(?:\.5)?) ba"
    rf" RENT (?P<rent>{SPAN})/mo(?=\s|$)"
)
TERMS = re.compile(
    rf"(?<!\S)Rental Terms Rent: (?P<rent>{SPAN})(?: Admin Fee: (?P<admin>{USD}))?"
    rf"(?: Application Fee: (?P<application>{USD}))?(?: Security Deposit: (?P<deposit>{USD}))?"
    r"(?: Available (?P<available>Now|[0-9]{1,2}/[0-9]{1,2}/[0-9]{2}))?"
    r"(?:(?<=Now)(?= )|(?<=/[0-9][0-9])(?= )|(?= (?:Pet Policy|Amenities|Utilities Included|Appliances|Required Recurring Fees|"
    r"Optional Recurring Fees|RENT|Apply Now|Contact Us)\b|$))"
)


def endpoint(url):
    if not isinstance(url, str) or not url.startswith("https://") or any(c in url for c in "?#"):
        return None
    if not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        return None
    try:
        p = urlsplit(url)
    except ValueError:
        return None
    if p.netloc in PROPERTIES:
        if UNIT.fullmatch(p.path):
            return "unit"
        if PLAN.fullmatch(p.path):
            return "plan"
    if p.netloc in MANAGERS and LISTING.fullmatch(p.path):
        return "manager"
    return None


def _span(m):
    return {"start": m.start(), "end": m.end(), "excerpt": m[0]}


def _bounds(label):
    values = label.split(" - ")
    numbers = [Decimal(x[1:].replace(",", "")) for x in values]
    return numbers[0], numbers[-1]


def _valid_date(label):
    if not label or label == "Now":
        return True
    try:
        if "/" in label:
            m, d, y = map(int, label.split("/"))
            date(2000 + y, m, d)
        else:
            # Check calendar shape only. A missing year stays missing.
            datetime.strptime("2000 " + label, "%Y %b %d")
    except ValueError:
        return False
    return True


def _manager(text):
    headers = list(HEADER.finditer(text))
    terms = list(TERMS.finditer(text))
    if (len(headers) != 1 or len(terms) != 1 or text.count("Rental Terms Rent:") != 1
            or headers[0].end() > terms[0].start()):
        return []
    header, term = headers[0], terms[0]
    if header["rent"] != term["rent"] or not _valid_date(term["available"]):
        return []
    low, high = _bounds(header["rent"])
    if high < low:
        return []
    return [dict(
        source_pointer=f"text:{header.start()}-{header.end()},{term.start()}-{term.end()}",
        record_type="listing_terms", evidence=[_span(header), _span(term)],
        bedrooms=header["beds"], baths=header["baths"], available=term["available"],
        rent=header["rent"], cadence="/mo", payer_basis=None, lease_months=None,
        application_fee=term["application"], security_deposit=term["deposit"],
        admin_fee=term["admin"], all_in_cost=None,
    )]


def _offer(m, detail):
    g = m.groupdict()
    if not (g["building"] or g["floor"]) or not _valid_date(g["available"]):
        return None
    if g["display"]:
        low, high = _bounds(g["display"])
        if high < low or low < _bounds(g["base"])[0]:
            return None
    return dict(
        source_pointer=f"text:{m.start()}-{m.end()}",
        record_type="unit_detail" if detail else "unit_card", evidence=[_span(m)],
        unit=g["unit"], bedrooms=g.get("beds"), baths=g.get("baths"), area_sqft=g["area"],
        floor=g["floor"], building=g["building"], plan=g.get("plan"),
        feature=g.get("feature"), qualification_notice=g.get("qualification"), available=g["available"],
        displayed_monthly=g["display"], cadence="/mo*" if g["display"] else None,
        base_rent=g["base"] or g["base_only"], starting_at=g["minimum"],
        lease_months=g["months"] or g["term"], payer_basis=None, all_in_cost=None,
    )


def extract_text(url, text):
    """Offsets address stored text, not original HTML or rendered geometry."""
    kind = endpoint(url)
    if not kind or not text or len(text) > MAX_BYTES:
        return []
    if kind == "manager":
        return _manager(text)
    if kind == "unit":
        matches = list(DETAIL.finditer(text))
        if len(matches) != 1 or not text.startswith(matches[0]["unit"] + " "):
            return []
        row = _offer(matches[0], True)
        return [row] if row else []
    rows = []
    seen = set()
    for m in CARD.finditer(text):
        key = m["unit"], m["building"]
        if key in seen:
            return []
        seen.add(key)
        row = _offer(m, False)
        if row:
            rows.append(row)
    return rows


def extract_raw(url, raw):
    """Match the collector's offline text projection for a verified HTML body."""
    if (not endpoint(url) or len(raw) > MAX_BYTES or not raw[:10].lstrip().startswith(b"<")):
        return []
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(raw.decode("utf8", "replace"), "html.parser")
    for node in soup.select("script,style,noscript"):
        node.decompose()
    return extract_text(url, soup.get_text(" ", strip=True))


def _identity(host, url, row):
    if row["record_type"] == "listing_terms":
        return ("listing", host, urlsplit(url).path)
    return ("unit", host, row["building"], row["unit"])


def _quote(row):
    return tuple(row.get(k) for k in (
        "displayed_monthly", "base_rent", "starting_at", "rent", "lease_months",
        "cadence", "area_sqft", "floor", "available",
        "application_fee", "admin_fee", "security_deposit",
    ))


def summary(items):
    """Keep repeated observations and changes separate from literal identities."""
    pages = Counter()
    by_type = Counter()
    publishers, operators, urls = set(), set(), set()
    prices = defaultdict(set)
    roles = defaultdict(set)
    stats = Counter()
    for page in items:
        pages[page["status"]] += 1
        host = urlsplit(page["url"]).hostname
        for row in page["rows"]:
            name = row["record_type"]
            by_type[name] += 1
            publishers.add(host)
            if host in MANAGERS:
                operators.add(host)
            urls.add(page["url"])
            key = _identity(host, page["url"], row)
            prices[key].add(_quote(row))
            roles[key].add(name)
            for field in ("displayed_monthly", "base_rent", "starting_at", "lease_months",
                          "security_deposit", "admin_fee", "application_fee", "rent"):
                if row.get(field) is not None:
                    stats[field] += 1
    return dict(
        candidate_pages=sum(pages.values()), pages=dict(pages), source_urls=len(urls),
        observed_hosts=len(publishers), manager_subdomains=len(operators),
        property_domains=len(publishers - operators),
        observations=sum(by_type.values()), by_type=dict(by_type), observed_fields=dict(stats),
        literal_identities=len(prices), listing_ids=sum(k[0] == "listing" for k in prices),
        unit_keys=sum(k[0] == "unit" for k in prices),
        matched_across_templates=sum(len(v) > 1 for v in roles.values()),
        distinct_quote_variants=sum(map(len, prices.values())),
        identities_with_variants=sum(len(v) > 1 for v in prices.values()),
        repeated_quotes=sum(by_type.values()) - sum(map(len, prices.values())),
    )


def observations(db, ceiling):
    index = IndexedText(db)
    for doc, url, sha, clock, archive, complete, origin in db.execute(
        """SELECT id,url,sha,captured_at,archive_at,complete,origin FROM documents WHERE id<=?
           AND (url GLOB 'https://*/floorplans/*' OR url GLOB 'https://*.appfolio.com/listings/detail/*')
           ORDER BY id""", (ceiling,)
    ):
        if not endpoint(url):
            continue
        item = dict(doc_id=doc, url=url, captured_at=clock, source_sha=sha, text_sha=None,
                    status="ineligible", rows=[])
        try:
            stamped = datetime.fromisoformat(clock).utcoffset() is not None
        except (ValueError, TypeError):
            stamped = False
        if (stamped and origin == "guarded_capture" and complete == 1 and archive is None
                and re.fullmatch(r"[0-9a-f]{64}", sha or "")):
            body = index.read(doc, max_bytes=MAX_BYTES)
            if body:
                item["text_sha"] = sha256(body.encode()).hexdigest()
                item["rows"] = extract_text(url, body)
                item["status"] = "indexed" if item["rows"] else "unmatched"
            else:
                item["status"] = "missing_text"
        yield item


def replay(queue, dest, *, verify=False):
    with closing(sqlite3.connect(queue.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        db.execute("BEGIN")
        last = db.execute("SELECT coalesce(max(id),0) FROM documents").fetchone()[0]
        if verify:
            saved = json.loads(dest.read_text(encoding="utf8"))
            limit = saved["last_document"]
            if type(limit) is not int or not 0 < limit <= last:
                raise ValueError("Invalid document boundary")
            last = limit
        pages = list(observations(db, last))
    data = dict(last_document=last, adapter_version=VERSION, summary=summary(pages), sources=pages)
    if not data["summary"]["observations"]:
        raise ValueError("No recognized listings")
    if verify:
        if json.dumps(saved, sort_keys=True) != json.dumps(data, sort_keys=True):
            raise ValueError("Saved listing evidence differs from source replay")
    else:
        with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
            path = Path(folder) / "listings.json"
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
            path.chmod(0o600)
            os.link(path, dest)
    return data["summary"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--queue", type=Path, default=STATE / "queue.sqlite")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    print(json.dumps(replay(args.queue, args.snapshot, verify=args.verify), sort_keys=True))
