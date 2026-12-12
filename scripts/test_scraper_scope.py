import sqlite3
import unittest
from types import SimpleNamespace

import scraper_scope as scope

HOST = "alexanwaterloo.com"
PARENT = "https://" + HOST + "/floorplans/a1/"
LINK = "/floorplans/unit-" + "a"*32 + "/"
URL = "https://" + HOST + LINK
REG = dict(property_id="ahost-2905", source_class="operator-agency",
           address="700 E 11th Street, Austin, TX 78701", source_url="https://" + HOST + "/contact/")
HTML = ('<meta name="robots" content="index,follow"><body>700 East 11th Street | Austin, TX 78701 '
        f'<a href="{LINK}">#17</a></body>')


class ScopeTests(unittest.TestCase):
    def test_exact_unit_anchor_requires_matching_parent_site_address_and_both_labels(self):
        self.assertEqual(scope.anchors(PARENT, HTML, REG), {LINK: "#17"})
        for altered in (HTML.replace("700", "701"), HTML.replace("index,follow", "noindex,follow"),
                        HTML.replace("#17", "Apply now"), HTML.replace("<a ", '<a rel="nofollow" '),
                        HTML.replace(LINK, LINK+"?signature=none"), HTML.replace("<a ", "<form><a "),
                        HTML + f'<a href="{LINK}">#16</a>', HTML + "<base href='/'>"):
            self.assertEqual(scope.anchors(PARENT, altered, REG), {})
        self.assertEqual(scope.anchors(PARENT, HTML, REG | dict(property_id="different")), {})

    def setUp(self):
        self.queue = sqlite3.connect(":memory:")
        self.addCleanup(self.queue.close)
        self.queue.executescript("""CREATE TABLE jobs(url,canonical_url,state,attempts,quality_category);
          CREATE TABLE sources(url); CREATE TABLE queue(url); CREATE TABLE holds(host);
          CREATE TABLE documents(url);""")
        self.worker = SimpleNamespace(
            q=SimpleNamespace(public_url=lambda u: True),
            quality=SimpleNamespace(classify=lambda u, m: {"category":"offers"}),
            put=lambda d, u, _, m: d.execute("INSERT INTO jobs VALUES(?,?,'ready',0,'offers')", (u,u)))
        self.entries = {URL: dict(parent_url=PARENT, source_witness=dict(literal=LINK))}

    def submit(self, apply):
        return scope.submit(self.queue, self.queue, self.worker, self.entries, set(), apply)["counts"]

    def test_no_writes_on_preview_and_rerun(self):
        self.assertEqual(self.submit(False), {"eligible":1})
        self.assertEqual(self.submit(True), {"submitted":1})
        self.assertEqual(self.submit(True), {"already_seen":1})
        self.assertEqual(self.queue.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)

    def test_hold_or_previous_review_blocks_submission_even_with_alias(self):
        self.queue.execute("INSERT INTO holds VALUES(?)", (HOST,))
        self.queue.commit()
        self.assertEqual(self.submit(True), {"held":1})
        with self.queue:
            self.queue.execute("DELETE FROM holds")
            self.queue.execute("INSERT INTO queue VALUES(?)", (URL.rstrip("/"),))
        self.assertEqual(self.submit(True), {"already_seen":1})
        self.assertEqual(self.queue.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)
