import sqlite3
import tempfile
from pathlib import Path
import unittest

from scraper_dispatch import audit


class DispatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "queue.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE jobs(state,host,quality_category,due,attempts);
            CREATE TABLE holds(host TEXT PRIMARY KEY);
            CREATE TABLE host_schedule(host TEXT PRIMARY KEY,next_due);
            INSERT INTO holds VALUES('held');
            INSERT INTO host_schedule VALUES('cooling',101),('first',100);
            INSERT INTO jobs VALUES
                ('ready','held','offers',0,0),('ready','cooling','offers',0,0),
                ('ready','first','offers',100,0),('normal_ready','first','offers',10,2),
                ('retry','second','academics',50,1),('retry','second','offers',101,1),
                ('retry','stopped','offers',50,3),('ready','unknown','offers',NULL,0),
                ('leased','first','offers',0,0),('review','review','offers',0,0),
                ('hold','held','offers',0,0),('done','first','offers',0,0);
        """)

    def test_eligibility_matches_claim_conditions(self):
        before = self.db.execute("PRAGMA data_version").fetchone()
        for now in (0, 50, 100, 101):
            expected = self.db.execute("""SELECT count(*),count(distinct j.host)
                FROM jobs j LEFT JOIN host_schedule h ON h.host=j.host
                WHERE j.state IN ('ready','retry','normal_ready') AND j.attempts<3
                AND j.due<=? AND coalesce(h.next_due,0)<=?
                AND j.host NOT IN (SELECT host FROM holds)""", (now, now)).fetchone()
            result = audit(self.path, now)
            self.assertEqual((result["eligible"], result["eligible_hosts"]), expected)
            self.assertEqual(result["nominal"], 8)
            self.assertEqual(sum(result["gates"].values()), 8)
        self.assertEqual(self.db.execute("PRAGMA data_version").fetchone(), before)

    def test_held_hosts_do_not_inflate_coverage(self):
        result = audit(self.path, 100)
        self.assertEqual(result["eligible_roles"], {"offers": 2, "academics": 1})
        self.assertEqual(result["largest_publishers"], [{"host":"first","jobs":2}, {"host":"second","jobs":1}])
        self.assertEqual(result["gates"], dict(eligible=3, held_host=1, host_cooldown=1,
                                              not_due=1, exhausted=1, incomplete=1))

    def test_unknown_hold_excludes_all_otherwise_ready_hosts(self):
        self.db.execute("INSERT INTO holds VALUES(NULL)")
        self.db.commit()
        result = audit(self.path, 100)
        self.assertEqual(result["eligible"], 0)
        self.assertEqual(result["gates"]["unknown_hold"], 3)
