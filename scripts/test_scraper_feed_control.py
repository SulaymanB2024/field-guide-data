import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scraper_feed_control import ControlReader


class ControlTests(unittest.TestCase):
    def read(self, root, **snapshots):
        config = {'control': {'max_age_seconds':300}}
        for key,value in snapshots.items():
            path = root/(key+'.json')
            path.write_text(json.dumps(value))
            config['control'][key] = str(path)
        return config

    def test_missing_pc_stays_missing_while_local_mac_is_sampled(self):
        with tempfile.TemporaryDirectory() as folder:
            result = ControlReader({},Path(folder)).poll(1000)
            panels = {p['id']:p for p in result['panels']}
            self.assertNotIn('pc',panels)
            self.assertEqual(panels['local']['state'],'sampled')
            self.assertNotIn('cpu_percent',result['usage']['local'])

    def test_cpu_utilization_uses_measured_tick_delta(self):
        with tempfile.TemporaryDirectory() as folder:
            reader=ControlReader({},Path(folder))
            with patch('scraper_feed_control._cpu_ticks',side_effect=[(100,100,800,0),(130,110,860,0)]):
                first=reader.poll(1000)
                second=reader.poll(1005)
            self.assertNotIn('cpu_percent',first['usage']['local'])
            self.assertEqual(second['usage']['local']['cpu_percent'],40.0)

    def test_frozen_lane_is_separate_and_stale_budget_is_not_current_capacity(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            config=self.read(root,lane_queue_file={'schema':'north-texas-quote-queue/1','property_count':55,'source_count':69,'eligible_source_count':49,'scope':'Frozen lane only','ready_fact_types':{'rent':50},'execution':{'worker_running':False,'status':'completed_finite_window'}},budget_file={'updated_at':100,'daily_usage':{'origin_requests':25},'limits':{'origin_requests_per_day':100}})
            result=ControlReader(config,root).poll(1000);panels={p['id']:p for p in result['panels']}
            self.assertIn('55 properties',panels['lane']['summary'])
            self.assertIn('Frozen lane only',panels['lane']['details'])
            self.assertEqual(panels['budget']['state'],'stale')
            self.assertEqual(result['usage']['remaining_budget'],{})

    def test_stale_pc_and_transport_expiry(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            config=self.read(root,pc_file={'updated_at':100,'status':'healthy','cpu_percent':50},transport_file={'updated_at':990,'expires_at_epoch':999,'models_transport_healthy':True})
            panels={p['id']:p for p in ControlReader(config,root).poll(1000)['panels']}
            self.assertEqual(panels['pc']['state'],'stale')
            self.assertEqual(panels['transport']['state'],'stale')

    def test_paginated_queue_holds_and_actual_budget(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            config=self.read(root,queue_file={'updated_at':990,'sources':[{'id':'held','paused':True,'pause_reason':'access_denied'},{'id':'due','paused':False,'next_due':800}],'next_after':'due','queued_backfills':4,'daily_usage':{'origin_requests':75,'captured_bytes':50},'limits':{'origin_requests_per_day':100,'captured_bytes_per_day':200}})
            result=ControlReader(config,root).poll(1000);panels={p['id']:p for p in result['panels']}
            self.assertEqual(panels['queue']['state'],'partial')
            self.assertIn('1 due',panels['queue']['summary'])
            self.assertIn('access_denied',' '.join(panels['holds']['details']))
            self.assertIn('host holds not reported',panels['holds']['summary'])
            self.assertEqual(result['usage']['remaining_budget']['origin_requests'],25)

    def test_guard_actions_are_metadata_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);config=self.read(root,transport_file={'updated_at':990,'paused':True,'waiting_reason':'manual hold'})
            config['control']['guard_actions']=['pause','resume','arbitrary command']
            panels={p['id']:p for p in ControlReader(config,root).poll(1000)['panels']}
            self.assertEqual(panels['transport']['state'],'paused')
            self.assertEqual(panels['transport']['actions'],['pause','resume'])

    def test_budget_fallback_preserves_queue_staleness(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            config=self.read(root,queue_file={'updated_at':100,'sources':[],'daily_usage':{'origin_requests':75},'limits':{'origin_requests_per_day':100}})
            panels={p['id']:p for p in ControlReader(config,root).poll(1000)['panels']}
            self.assertEqual(panels['budget']['state'],'stale')
            self.assertEqual(panels['budget']['updated_at'],100)

    def test_health_and_guard_preserve_separate_freshness(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            config=self.read(root,transport_file={'updated_at':990,'models_transport_healthy':True,'mode':'protected_proxy'},guard_file={'updated_at':100,'paused':True,'last_error':'prior transport failure'})
            panels={p['id']:p for p in ControlReader(config,root).poll(1000)['panels']}
            self.assertEqual(panels['transport']['state'],'partial')
            self.assertIn('guard stale',' '.join(panels['transport']['details']))
            self.assertEqual(panels['errors']['state'],'stale')
            self.assertIn('prior transport failure',' '.join(panels['errors']['details']))

    def test_absence_of_error_does_not_establish_transport_health(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            config=self.read(root,transport_file={'updated_at':990,'last_error':None,'waiting_reason':None})
            panels={p['id']:p for p in ControlReader(config,root).poll(1000)['panels']}
            self.assertEqual(panels['transport']['state'],'unknown')

    def test_only_proven_sqlite_schema_is_queried(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);p=root/'queue.sqlite'
            db=sqlite3.connect(p)
            db.executescript('CREATE TABLE source_state(id TEXT,paused INTEGER,next_due INTEGER,pause_reason TEXT,consecutive_failures INTEGER);CREATE TABLE jobs(finished_run TEXT);INSERT INTO source_state VALUES("a",1,0,"policy_hold",0);INSERT INTO jobs VALUES(NULL);')
            db.commit();db.close()
            result=ControlReader({'control':{'queue_file':str(p)}},root).poll()
            panels={p['id']:p for p in result['panels']}
            self.assertIn('1 backfills',panels['queue']['summary'])
            self.assertIn('policy_hold',' '.join(panels['holds']['details']))


if __name__=='__main__':
    unittest.main()
