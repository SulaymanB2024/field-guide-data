import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import listing_evidence as le

UNIT = "https://700river.com/floorplans/unit-" + "a"*32 + "/"
PLAN = "https://700river.com/floorplans/a1/"
MANAGER = "https://utpmt.appfolio.com/listings/detail/" + "a"*8 + "-1234-1234-1234-" + "b"*12
PRICE = "$1,455.50 - $1,555.50 /mo* 12 months $1,405 Base Rent"
DETAIL = ("#0712 | Rent #0712 1 bed 1.5 bath 712 sq. ft. Floorplan A1 Building 7 "
          "Floor 1 Available Jan 05 " + PRICE + " Lease Now")
CARD = "#0712 Building 7 Floor 1 712 sq. ft. " + PRICE + " Available Jan 05"
TERMS = ("BED / BATH 1 bd / 1 ba RENT $1,540/mo Details Rental Terms Rent: $1,540 "
         "Admin Fee: $150 Application Fee: $45 Security Deposit: $600 Available 1/4/27 Pet Policy")


class PublicListings(unittest.TestCase):
    def test_endpoints_require_known_https_publisher_and_exact_public_paths(self):
        for url, kind in ((UNIT, "unit"), (PLAN, "plan"), (MANAGER, "manager")):
            self.assertEqual(le.endpoint(url), kind)
            for other in (url + "?", url + "#", url + "?ref=1", url + "contact_us_form",
                          url.replace("https:", "http:"), url.replace("https://", "https://user@"),
                          url.replace(".com", ".com.example"), url.replace(".com", ".com:443"),
                          url.replace(".com", ".co\nm"), url.replace(".com", ".com.")):
                self.assertIsNone(le.endpoint(other), other)
        self.assertIsNone(le.endpoint(UNIT.replace("unit-", "unit-0")))
        self.assertIsNone(le.endpoint(MANAGER.replace("utpmt.", "unknown.")))
        self.assertIsNone(le.endpoint(MANAGER.replace("detail", "rental_applications")))
        self.assertIsNone(le.endpoint(PLAN.replace("a1", "../a1")))

    def test_detail_preserves_literal_monthly_base_and_clock(self):
        row, = le.extract_text(UNIT, DETAIL)
        self.assertEqual(row["unit"], "#0712")
        self.assertEqual(row["displayed_monthly"], "$1,455.50 - $1,555.50")
        self.assertEqual(row["base_rent"], "$1,405")
        self.assertEqual(row["lease_months"], "12")
        self.assertEqual(row["available"], "Jan 05")
        self.assertEqual(row["cadence"], "/mo*")
        self.assertIsNone(row["all_in_cost"])
        self.assertIsNone(row["payer_basis"])
        span, = row["evidence"]
        self.assertEqual(DETAIL[span["start"]:span["end"]], span["excerpt"])

    def test_starting_at_and_base_alone_never_assume_monthly(self):
        for text, field in (("Starting at $1,555", "starting_at"), ("Base Rent $1,555", "base_rent")):
            result, = le.extract_text(UNIT, DETAIL.replace(PRICE, text))
            self.assertEqual(result[field], "$1,555")
            for k in ("cadence", "displayed_monthly", "lease_months"):
                self.assertIsNone(result[k])

    def test_invalid_rows_fail_closed(self):
        for altered in (DETAIL.replace("$1,405", "$1,500"), DETAIL.replace("Jan 05", "Feb 30"),
                        DETAIL.replace("#0712", "#444", 1), DETAIL + " " + DETAIL,
                        DETAIL.replace("$1,555.50", "$1,000.00"), DETAIL.replace("Floor 1", "Floor 1/2"),
                        DETAIL.replace("/mo*", "per installment"), DETAIL.replace("$1,405", "$1,40"),
                        DETAIL.replace(" Building 7 Floor 1", "")):
            self.assertFalse(le.extract_text(UNIT, altered), altered)

    def test_card_ambiguity_and_qualifications(self):
        self.assertFalse(le.extract_text(PLAN, CARD + " " + CARD))
        rows = le.extract_text(PLAN, CARD + " " + CARD.replace("#0712", "#0713"))
        self.assertEqual([row["unit"] for row in rows], ["#0712", "#0713"])
        row, = le.extract_text(UNIT, DETAIL.replace("Floorplan", "Find out if you qualify Floorplan"))
        self.assertEqual(row["qualification_notice"], "Find out if you qualify")

    def test_bath_features_and_basement(self):
        body = DETAIL.replace("bath 712", "bath Study 712").replace("Floor 1", "Floor B")
        row, = le.extract_text(UNIT, body)
        self.assertEqual((row["feature"], row["floor"]), ("Study", "B"))
        body = DETAIL.replace(" Floor 1", "")
        row, = le.extract_text(UNIT, body)
        self.assertIsNone(row["floor"])
        self.assertEqual(row["building"], "7")

    def test_manager_requires_agreement_and_keeps_fees_distinct(self):
        row, = le.extract_text(MANAGER, TERMS)
        self.assertEqual(row["rent"], "$1,540")
        self.assertEqual(row["application_fee"], "$45")
        self.assertEqual(row["security_deposit"], "$600")
        self.assertEqual(row["admin_fee"], "$150")
        self.assertEqual(row["cadence"], "/mo")
        self.assertEqual(len(row["evidence"]), 2)
        for altered in (TERMS.replace("$1,540", "$1,654", 1), TERMS.replace("/mo", ""),
                        TERMS.replace("1/4/27", "2/30/27"), TERMS + " " + TERMS,
                        TERMS.replace("$600", "$600 - $900")):
            self.assertFalse(le.extract_text(MANAGER, altered), altered)

    def test_script_style_and_noscript_are_excluded(self):
        html = (f"<html><body><script>{DETAIL}</script><style>{DETAIL}</style>"
                f"<noscript>{DETAIL}</noscript><p>{DETAIL}</p></body></html>").encode()
        self.assertEqual(le.extract_raw(UNIT, html), le.extract_text(UNIT, DETAIL))
        self.assertFalse(le.extract_raw(UNIT, DETAIL.encode()))

    def test_one_identity_two_quotes_without_silent_overwrite(self):
        pages = [dict(url=u, status="indexed", rows=le.extract_text(u, body))
                 for u, body in ((UNIT, DETAIL), (PLAN, CARD), (PLAN, CARD.replace("$1,405", "$1,400")))]
        data = le.summary(pages)
        self.assertEqual(data["literal_identities"], 1)
        self.assertEqual(data["matched_across_templates"], 1)
        self.assertEqual(data["observations"], 3)
        self.assertEqual(data["repeated_quotes"], 1)
        self.assertEqual(data["identities_with_variants"], 1)
        self.assertEqual(data["distinct_quote_variants"], 2)

    def test_offline_snapshot_scopes_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, dest = Path(tmp)/"queue.sqlite", Path(tmp)/"listings.json"
            d = sqlite3.connect(db)
            d.executescript("""create table documents(id integer primary key,url,sha,captured_at,
              archive_at,complete,origin,title); create table search(doc_id, title, body);""")
            for i in range(1, 7):
                d.execute("insert into documents values(?,?,?,?,?,?,?,?)",
                          (i, UNIT, "a"*64, "2026-11-30T10:00:00Z" if i != 5 else "2026",
                           None if i != 2 else "old", int(i != 3),
                           "guarded_capture" if i != 4 else "other", "title"))
                if i != 6:
                    d.execute("insert into search(rowid,doc_id,title,body) values(?,?,?,?)",
                              (i+8, i, "title", DETAIL))
            d.commit()
            d.close()
            totals = le.replay(db, dest)
            self.assertEqual(totals["pages"], dict(indexed=1, ineligible=4, missing_text=1))
            self.assertEqual(totals, le.replay(db, dest, verify=True))
            with self.assertRaises(FileExistsError):
                le.replay(db, dest)
            snapshot = json.loads(dest.read_text())
            snapshot["sources"][0]["rows"][0]["base_rent"] = "$999"
            dest.write_text(json.dumps(snapshot))
            with self.assertRaises(ValueError):
                le.replay(db, dest, verify=True)
