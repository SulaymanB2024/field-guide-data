"""Strict provider adapters for public, saved leasing JSON. No network calls."""

from datetime import date
import hashlib
import json
import math
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlsplit

VERSION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:20]
WP_HOSTS = frozenset({"pointesanmarcos.com", "uloftsapartments.com", "villageontelluride.com",
                      "wildwoodlubbock.com"})
CMS_PROPERTIES = {
    "elaneast.com": 1355253, "serenityatbriarcrest.com": 9197211,
    "www.forestpinesapartments.com": 9273146, "www.district53apartments.com": 8511134,
    "www.45flats.com": 8511129, "thechelseaaustin.com": 8819306,
}
WP = re.compile(r"/wp-json/wp/v2/floorplan(?:/([1-9][0-9]*))?")
YUGO_IDS = {"residenceId", "residenceContentId", "roomId"}


def endpoint(url):
    """Only the registered public publisher and the exact observed route."""
    if not isinstance(url, str) or not url.startswith("https://") or "#" in url or url.endswith("?"):
        return None
    if any(ord(c) <= 32 for c in url):
        return None
    try:
        parts = urlsplit(url)
        host = parts.netloc
        pairs = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True, max_num_fields=3)
    except ValueError:
        return None
    query = dict(pairs)
    if len(query) != len(pairs):
        return None
    if host in CMS_PROPERTIES and parts.path == "/CmsSiteManager/callback.aspx":
        if (query.get("act") == "Proxy/GetFloorPlans" and not query.keys() - {"act", "mppropertyid"}
                and query.get("mppropertyid", str(CMS_PROPERTIES[host])) == str(CMS_PROPERTIES[host])):
            return "cms-floorplans"
    elif host in WP_HOSTS and (path := WP.fullmatch(parts.path)):
        if not query or (not path[1] and set(query) == {"floorplan_type"}
                         and re.fullmatch(r"[1-9][0-9]*", query["floorplan_type"])):
            return "wp-floorplans"
    elif host == "yugo.com" and parts.path == "/en-gb/tenancyOptionsBySSId":
        if set(query) == YUGO_IDS and all(re.fullmatch(r"[1-9][0-9]*", v) for v in query.values()):
            return "yugo-ssid"
    return None


def checked(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique(pairs):
    result = dict(pairs)
    checked(len(result) == len(pairs), "Duplicate publisher key")
    return result


def finite(raw):
    value = float(raw)
    checked(math.isfinite(value), "Nonfinite publisher number")
    return value


def text(item, key):
    value = item.get(key) if isinstance(item, dict) else None
    checked(isinstance(value, str) and value.strip(), f"Missing {key}")
    return value


def objects(items):
    checked(isinstance(items, list) and items and all(isinstance(v, dict) for v in items),
            "Expected a nonempty list of records")
    return enumerate(items)


def identity(entry, seen):
    key = entry.get("id")
    checked(type(key) is int and key > 0 and key not in seen, "Invalid or duplicate plan id")
    seen.add(key)
    return key


def cms(source, host):
    checked(isinstance(source, dict) and type(source.get("id")) is int
            and source["id"] == CMS_PROPERTIES[host], "Unexpected property identity")
    result, seen = [], set()
    for i, item in objects(source.get("floorplans")):
        plan = identity(item, seen)
        for key in ("minimumMarketRent", "maximumMarketRent", "depositAmount"):
            value = item.get(key)
            checked(type(value) in (int, float) and value >= 0, f"Invalid {key}")
        result.append(dict(
            record_type="cms_floorplan", source_pointer=f"/floorplans/{i}", raw_record=item,
            provider_property_id=source["id"], provider_property_name=text(source, "name"),
            provider_floorplan_id=plan, plan_name=text(item, "name"),
            bedrooms_text=text(item, "bedRooms"), bathrooms_text=text(item, "bathRooms"),
            displayed_rent=text(item, "rentRange"), pricing_note=item.get("comment"),
            amount=None, payment_period=None, price_basis=None, source_modified=source.get("modifiedTimestamp"),
        ))
    return result


def wordpress(source, parts):
    target = WP.fullmatch(parts.path)[1]
    category = dict(parse_qsl(parts.query)).get("floorplan_type")
    if target:
        checked(isinstance(source, dict), "Expected one published plan")
    if category and source == []:
        return [dict(record_type="wp_empty_collection", source_pointer="", raw_record=source,
                     publisher=parts.netloc, requested_floorplan_type=category, observed_posts=0)]
    result, seen = [], set()
    for i, item in objects([source] if target else source):
        post = identity(item, seen)
        checked(not target or str(post) == target, "Wrong post id")
        checked(item.get("status") == "publish" and item.get("type") == "floorplan",
                "Unpublished or unrelated entry")
        slug = text(item, "slug")
        checked(re.fullmatch(r"[a-z0-9-]+", slug) and
                item.get("link") == f"https://{parts.netloc}/floorplan/{slug}/", "Plan link mismatch")
        types = item.get("floorplan_type")
        checked(isinstance(types, list) and all(type(t) is int for t in types)
                and (not category or int(category) in types), "Category mismatch")
        meta = item.get("meta")
        for key in ("id", "bedrooms", "bathrooms", "size_min", "size_max", "price_min", "price_max", "available_units"):
            numeric = r"[0-9]+" if key in ("id", "available_units") else r"[0-9]+(?:\.[0-9]+)?"
            checked(re.fullmatch(numeric, text(meta, key)), f"Invalid plan {key}")
        result.append(dict(
            record_type="wp_floorplan", source_pointer="" if target else f"/{i}", raw_record=item,
            publisher=parts.netloc, post_id=post, provider_floorplan_id=meta["id"],
            plan_name=text(item.get("title"), "rendered"), plan_url=item["link"],
            bedrooms_text=meta["bedrooms"], bathrooms_text=meta["bathrooms"],
            available_units_text=meta["available_units"], price_min_text=meta["price_min"],
            price_max_text=meta["price_max"], source_last_sync=meta.get("last_sync"),
            amount=None, payment_period=None, price_basis=None,
        ))
    return result


def yugo(source, query):
    checked(isinstance(source, dict), "Expected a tenancy object")
    residence, room = source.get("residence"), source.get("room")
    checked(isinstance(residence, dict) and isinstance(room, dict)
            and residence.get("id") == query["residenceId"] and room.get("id") == query["roomId"]
            and str(residence.get("contentId")) == query["residenceContentId"], "Room identity mismatch")
    result = []
    for i, year in objects(source.get("tenancy-options")):
        for j, item in objects(year.get("tenancyOption")):
            start, end = text(item, "startDate"), text(item, "endDate")
            checked(date.fromisoformat(start) < date.fromisoformat(end), "Invalid lease dates")
            # Several bathroom and window variants share the provider's lease ID.
            # Preserve every observation by its position in the published source.
            result.append(dict(
                record_type="yugo_room_option", source_pointer=f"/tenancy-options/{i}/tenancyOption/{j}",
                raw_record=item, provider_property_id=residence["id"], provider_property_name=text(residence, "name"),
                provider_room_id=room["id"], provider_room_name=text(room, "name"),
                provider_lease_term_id=text(item, "id"), provider_floorplan_id=item.get("floorPlanId"),
                option_name=text(item, "name"), displayed_rent=text(item, "rent"),
                tenancy_status=text(item, "status"), lease_start=start, lease_end=end,
                academic_year_from=year.get("fromYear"), academic_year_to=year.get("toYear"),
                amount=None, payment_period=item.get("rentPeriod"), price_basis=None,
            ))
    return result


def leasing_records(raw, url):
    name = endpoint(url)
    checked(name, "Unknown leasing endpoint")
    source = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique,
                        parse_float=finite, parse_constant=finite)
    parts = urlsplit(url)
    if name == "wp-floorplans":
        return wordpress(source, parts)
    if name == "cms-floorplans":
        return cms(source, parts.netloc)
    return yugo(source, dict(parse_qsl(parts.query)))
