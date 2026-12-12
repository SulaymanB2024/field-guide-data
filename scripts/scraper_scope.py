"""Submit exact publicly witnessed Austin unit anchors to the standing queue.

Only inspected publisher plans qualify. This command cannot fetch a page,
retry a job, release a host or replace an existing source assignment.
"""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from listing_evidence import endpoint
from retained_listings import ACQUISITION, read_source
from scraper_service import BASE, PROJECT, STATE

# Street and Postal code are independently checked in both the registry and page.
SITES = {
    "alexanwaterloo.com": ("directory:ahost-2905", r"\b700 E(?:ast)? 11th Street\b", "78701"),
    "thegroveaptsatx.com": ("directory:ahost-3097", r"\b4424 Jackson Ave\b", "78731"),
}
RAW_UNIT_LINK = re.compile(r"/floorplans/unit-[a-f0-9]{32}/")
UNIT_LABEL = re.compile(r"#[0-9A-Za-z-]{1,18}")


def anchors(parent, body, registration):
    host = urlsplit(parent).netloc
    if host not in SITES or endpoint(parent) != "plan":
        return {}
    property_id, street, postal = SITES[host]
    if (registration.get("property_id") != property_id.removeprefix("directory:")
            or registration.get("source_class") != "operator-agency"
            or urlsplit(registration.get("source_url", "")).netloc != host):
        return {}
    soup = BeautifulSoup(body, "html.parser")
    robots = {t.get("content", "").lower().replace(" ", "") for t in soup.select('meta[name="robots"]')}
    if robots != {"index,follow"} or soup.find("base"):
        return {}
    for text in (registration.get("address", ""), " ".join(soup.get_text(" ", strip=True).split())):
        if not re.search(street + r"(?:,? | \| )Austin, TX " + postal + r"\b", text):
            return {}
    labels = {}
    for node in soup.select("a[href]"):
        literal = node.get("href")
        if not RAW_UNIT_LINK.fullmatch(literal):
            continue
        label = node.get_text(" ", strip=True)
        if (not UNIT_LABEL.fullmatch(label) or node.find_parent("form") or node.has_attr("download")
                or node.has_attr("onclick") or "nofollow" in node.get("rel", [])
                or label != labels.get(literal, label)):
            labels[literal] = None
        else:
            labels[literal] = label
    return {literal: label for literal, label in labels.items() if label}


def protected_hosts(registry, files):
    hosts = {row[0].lower().removeprefix("www.") for row in registry.execute("SELECT host FROM blocked")}
    for path in files:
        if path.exists():
            values = json.loads(path.read_text())
            if not isinstance(values, dict):
                raise ValueError("Unknown source holds format")
            hosts.update(h.lower().removeprefix("www.") for h in values)
    return hosts


def candidates(registry, root, excluded):
    result = {}
    for host, (pid, _, _) in SITES.items():
        if host in excluded:
            continue
        reg = registry.execute("SELECT payload FROM properties WHERE id=?", (pid,)).fetchone()
        if not reg:
            continue
        registration = json.loads(reg[0])
        for row in registry.execute("""SELECT * FROM sources WHERE url GLOB ?
             AND archive_at IS NULL AND raw_path IS NOT NULL ORDER BY captured_at DESC,id""",
             (f"https://{host}/floorplans/*",)):
            if endpoint(row["url"]) != "plan" or json.loads(row["ids"]) != [pid]:
                continue
            _, raw = read_source(root, row)
            for literal, label in anchors(row["url"], raw, registration).items():
                url = f"https://{host}{literal}"
                if endpoint(url) != "unit" or url in result:
                    continue
                result[url] = dict(
                    campuses=["utaustin"], source_family="observed same-publisher link",
                    source_registry="retained UT operator plan anchor",
                    parent_url=row["url"], parent_sha256=row["sha256"],
                    parent_captured_at=row["captured_at"], parent_registry_id=row["id"],
                    source_witness=dict(locator="a[href]", literal=literal, printed_label=label),
                    property_identity="not inferred from parent", discovery_depth=1,
                )
    return result


def known(queue, registry, url):
    parts = urlsplit(url)
    for host in (parts.netloc, "www." + parts.netloc):
        for path in (parts.path, parts.path.rstrip("/")):
            alias = "https://" + host + path
            for db, sql in ((registry, "SELECT 1 FROM sources WHERE url=?"),
                            (registry, "SELECT 1 FROM queue WHERE url=?"),
                            (queue, "SELECT 1 FROM jobs WHERE canonical_url=?"),
                            (queue, "SELECT 1 FROM jobs WHERE url=?"),
                            (queue, "SELECT 1 FROM documents WHERE url=?")):
                if db.execute(sql, (alias,)).fetchone():
                    return True
    return False


def submit(queue, registry, worker, candidates, excluded, apply):
    metrics = Counter()
    publishers = Counter()
    if apply:
        queue.execute("BEGIN IMMEDIATE")
    try:
        for url, meta in sorted(candidates.items()):
            parts = urlsplit(url)
            host = parts.netloc
            if (host not in SITES or endpoint(url) != "unit" or not worker.q.public_url(url)
                    or not RAW_UNIT_LINK.fullmatch(parts.path)
                    or urlsplit(meta["parent_url"]).netloc != host
                    or meta["source_witness"]["literal"] != parts.path
                    or worker.quality.classify(url, meta)["category"] != "offers"):
                raise ValueError("Unexpected route or utility decision")
            if host in excluded or queue.execute(
                    "SELECT 1 FROM holds WHERE host IN (?,?)", (host, "www."+host)).fetchone():
                metrics["held"] += 1
                continue
            if known(queue, registry, url):
                metrics["already_seen"] += 1
                continue
            publishers[host] += 1
            if apply:
                worker.put(queue, url, 0, meta)
                row = queue.execute("SELECT state,attempts,quality_category FROM jobs WHERE url=?", (url,)).fetchone()
                if not row or tuple(row) != ("ready", 0, "offers"):
                    raise ValueError("Unexpected job outcome")
                metrics["submitted"] += 1
            else:
                metrics["eligible"] += 1
        if apply:
            queue.commit()
    except BaseException:
        if apply:
            queue.rollback()
        raise
    return dict(applied=apply, counts=dict(metrics), publishers=dict(publishers), witnessed=len(candidates))


def run(apply=False):
    sys.path.insert(0, str(BASE))
    import autonomous_worker as worker
    if Path(worker.__file__).resolve() != (BASE / "autonomous_worker.py").resolve():
        raise RuntimeError("Unexpected standing worker")
    files = [STATE / "host-holds.json", BASE.parent / "ut/host-holds.json",
             PROJECT / "hard-extraction/host-holds.json", PROJECT / "am-native-depth-late/host-holds.json"]
    mode = "rw" if apply else "ro"
    with closing(sqlite3.connect((ACQUISITION / "state.sqlite").as_uri()+"?mode=ro", uri=True)) as source, \
         closing(sqlite3.connect((STATE / "queue.sqlite").as_uri()+"?mode="+mode, uri=True, timeout=10)) as queue:
        source.row_factory = sqlite3.Row
        queue.row_factory = sqlite3.Row
        proposed = candidates(source, ACQUISITION, protected_hosts(source, files))
        if apply and json.loads((STATE/"control.json").read_text()).get("paused") is not False:
            raise RuntimeError("Collector is paused")
        return submit(queue, source, worker, proposed, protected_hosts(source, files), apply)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    print(json.dumps(run(parser.parse_args().apply), sort_keys=True))
