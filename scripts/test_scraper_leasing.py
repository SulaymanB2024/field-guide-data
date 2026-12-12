"""Publisher fixtures exercise identity, ambiguity and local replay."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import replay_leasing
import scraper_leasing as leasing
import scraper_supervisor as s

WP = "https://pointesanmarcos.com/wp-json/wp/v2/floorplan"
CMS = "https://elaneast.com/CmsSiteManager/callback.aspx?act=Proxy/GetFloorPlans"
YUGO = "https://yugo.com/en-gb/tenancyOptionsBySSId?residenceId=101&residenceContentId=99&roomId=22"


def plan():
    return dict(id=54, slug="studio", link="https://pointesanmarcos.com/floorplan/studio/",
                title={"rendered": "Studio"}, status="publish", type="floorplan", floorplan_type=[4],
                meta=dict(id="091", bedrooms="0", bathrooms="1.5", size_min="350", size_max="352",
                          price_min="0", price_max="1249", available_units="0", last_sync="2026-10-29"))


def cms():
    return dict(id=1355253, name="Property", floorplans=[
        dict(id=2, name="A", bedRooms="S", bathRooms="1", rentRange="From $1,249",
             minimumMarketRent=1249, maximumMarketRent=0.0, depositAmount=0.0, comment="Restrictions apply")
    ])


def yugo():
    option = dict(id="12", floorPlanId=3, startDate="2027-08-12", endDate="2028-07-29",
                  name="Annual, private bedroom", status="ACTIVE", rent="$1,111")
    return {"residence": dict(id="101", contentId=99, name="Residence"), "room": dict(id="22", name="2x2"),
            "tenancy-options": [dict(fromYear=2027, toYear=2028, tenancyOption=[
                option, option | dict(name="Annual, private bedroom with bath", rent="$1,211")])]}


def parse(obj, url):
    return leasing.leasing_records(json.dumps(obj).encode(), url)


class SchemaTests(unittest.TestCase):
    def test_narrow_url_scope(self):
        for url in (WP, WP + "/54", WP + "?floorplan_type=4", YUGO, CMS, CMS + "&mppropertyid=1355253"):
            self.assertTrue(leasing.endpoint(url))
            for changed in (url.replace("https:", "http:"), url + "#x", url.replace(".com/", ".com.other/"),
                            url + ("&" if "?" in url else "?") + "token=value", url + " "):
                self.assertFalse(leasing.endpoint(changed))
        for bad in (WP + "/54?floorplan_type=4", WP + "_type", WP + "?floorplan_type=4&floorplan_type=4",
                    YUGO + "&roomId=22", YUGO.replace("roomId=22", "roomId="),
                    CMS + "&mppropertyid=1", CMS.replace("GetFloorPlans", "GetFees")):
            self.assertIsNone(leasing.endpoint(bad))
            with self.assertRaises(ValueError):
                parse([], bad)

    def test_plan_ids_and_list_positions(self):
        row, = parse([plan()], WP + "?floorplan_type=4")
        self.assertEqual(row["raw_record"], plan())
        self.assertEqual(row["source_pointer"], "/0")
        self.assertEqual(row["price_min_text"], "0")
        self.assertEqual(row["available_units_text"], "0")
        self.assertIsNone(row["amount"])
        self.assertIsNone(row["payment_period"])
        single, = parse(plan(), WP + "/54")
        self.assertEqual(single["source_pointer"], "")
        self.assertEqual(single["provider_floorplan_id"], "091")
        empty, = parse([], WP + "?floorplan_type=5")
        self.assertEqual(empty["record_type"], "wp_empty_collection")
        self.assertNotIn("available_units_text", empty)

    def test_publishers_and_ambiguous_plan_rejected(self):
        for item in [plan() | dict(id=True), plan() | dict(status="private"), plan() | dict(link="https://other/"),
                     plan() | dict(meta={}), plan() | dict(type="page"), plan() | dict(floorplan_type=[True])]:
            with self.assertRaises(ValueError):
                parse([item], WP)
        for data, url in (([plan(), plan()], WP), (plan(), WP + "/55"), ([plan()], WP+"?floorplan_type=5"),
                          ([], WP), ([plan()], WP + "/54")):
            with self.assertRaises(ValueError):
                parse(data, url)

    def test_preserve_pricing_note_and_zero_upper_bound(self):
        row, = parse(cms(), CMS)
        self.assertEqual(row["pricing_note"], "Restrictions apply")
        self.assertEqual(row["displayed_rent"], "From $1,249")
        self.assertEqual(row["raw_record"]["maximumMarketRent"], 0.0)
        self.assertIsNone(row["price_basis"])
        self.assertIsNone(row["amount"])
        for body in (cms() | dict(id=1), cms() | dict(floorplans=[])):
            with self.assertRaises(ValueError):
                parse(body, CMS)
        for bad in (False, -1, float("inf"), float("nan")):
            body = cms()
            body["floorplans"][0]["depositAmount"] = bad
            with self.assertRaises(ValueError):
                parse(body, CMS)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            leasing.leasing_records(b'{"id":2,"id":1}', CMS)

    def test_distinct_variants_sharing_a_lease_id_survive(self):
        a, b = parse(yugo(), YUGO)
        self.assertEqual(a["provider_lease_term_id"], b["provider_lease_term_id"])
        self.assertNotEqual(a["source_pointer"], b["source_pointer"])
        self.assertNotEqual(a["displayed_rent"], b["displayed_rent"])
        self.assertIsNone(b["payment_period"])
        self.assertEqual(b["lease_end"], "2028-07-29")
        for field in ("residenceId=101", "roomId=22", "residenceContentId=99"):
            with self.assertRaisesRegex(ValueError, "identity"):
                parse(yugo(), YUGO.replace(field, field + "1"))
        invalid = yugo()
        invalid["tenancy-options"][0]["tenancyOption"][1]["endDate"] = "2024-01-01"
        with self.assertRaises(ValueError):
            parse(invalid, YUGO)


class OfflineTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        patcher = patch.object(s, "PROJECT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.d = s.connect(self.root)
        self.addCleanup(self.d.close)
        self.q = sqlite3.connect(self.root / "queue.sqlite")
        self.addCleanup(self.q.close)
        self.q.executescript("""
            CREATE TABLE documents(id INTEGER PRIMARY KEY,url,sha,complete,captured_at,archive_at,raw_path,title);
            CREATE VIRTUAL TABLE search USING fts5(doc_id UNINDEXED,title,body);
        """)
        with self.q, self.d:
            self.d.execute("INSERT INTO issues(id,state,kind) VALUES('g','engineering','missing_adapter')")
            for n, (url, body) in enumerate(((WP, [plan()]), (WP + "/54", plan()),
                    (CMS, cms()), (YUGO, yugo()), (WP + "_type", [plan()])), 1):
                raw = json.dumps(body)
                sha = s.digest(raw)
                path = self.root / "captures" / s.digest(url) / "1" / "raw" / f"{sha}.gz"
                params = (n, url, sha, "2026-11-30T08:00:00Z", str(path))
                self.q.execute("INSERT INTO documents VALUES(?,?,?,1,?,NULL,?,'public')", params)
                self.q.execute("INSERT INTO search(rowid,doc_id,title,body) VALUES(?,?,'public',?)", (n + 1, n, raw))
                self.d.execute("""INSERT INTO captures(id,url,sha,complete,captured_at,raw_path,state,category,issue_id)
                    VALUES(?,?,?,1,?,?,'needs_adapter','offers','g')""", params)

    def test_recovery_exact_pointers_and_no_refresh(self):
        preview = replay_leasing.replay(self.root)
        self.assertEqual(preview["counts"]["verified"], 4)
        self.assertFalse((self.root / "captures").exists())
        result = replay_leasing.replay(self.root, True)
        self.assertEqual(result["counts"], preview["counts"])
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["counts"]["yugo_room_option"], 2)
        self.assertEqual(replay_leasing.replay(self.root, True)["counts"], {})
        self.assertEqual(self.d.execute("SELECT count(*) FROM refresh_sources").fetchone()[0], 0)
        for row in self.d.execute("SELECT * FROM source_records"):
            item = json.loads(row["record_json"])
            raw = json.loads(self.q.execute("SELECT body FROM search WHERE doc_id=?", (row["capture_id"],)).fetchone()[0])
            for key in row["source_pointer"].split("/")[1:]:
                raw = raw[int(key)] if isinstance(raw, list) else raw[key]
            self.assertEqual(raw, item["raw_record"])
        self.assertEqual(self.d.execute("SELECT state FROM captures WHERE id=5").fetchone()[0], "needs_adapter")

    def test_preserve_invalid_and_out_of_scope(self):
        with self.q, self.d:
            self.q.execute("UPDATE search SET body='[]' WHERE doc_id=1")
            self.d.execute("UPDATE captures SET state='deferred' WHERE id=2")
            self.d.execute("UPDATE captures SET complete=0 WHERE id=3")
            self.d.execute("UPDATE captures SET raw_path='unrelated' WHERE id=4")
        result = replay_leasing.replay(self.root, True)
        self.assertEqual(result["failed"], 2)
        self.assertEqual(self.d.execute("SELECT count(*) FROM records").fetchone()[0], 0)
        self.assertFalse((self.root / "captures").exists())
