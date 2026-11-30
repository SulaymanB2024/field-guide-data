import json
from pathlib import Path
import tempfile
import time
import unittest
import sqlite3
import io
import os
from unittest.mock import patch

from scraper_feed import Desk, Tail, Worker, clean, render, columns, Event, present,runner_matches


def message(text, phase='commentary'):
    return {'timestamp': '2026-11-30T16:30:00Z', 'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant', 'phase': phase, 'content': [{'type': 'output_text', 'text': text}]}}


class FeedTests(unittest.TestCase):
    def test_partial_append_and_rotation(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / 'session.jsonl'
            p.write_bytes(b'{"a":')
            tail = Tail(p)
            self.assertEqual(tail.read(), [])
            with p.open('ab') as f:
                f.write(b'1}\n{"b":2}\n')
            self.assertEqual(tail.read(), [{'a': 1}, {'b': 2}])
            self.assertEqual(tail.read(), [])
            p.write_text('{"c":3}\n')
            self.assertEqual(tail.read(), [{'c': 3}])

    def test_only_public_progress_is_shown(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / 'session.jsonl'
            records = [message('private thought', 'analysis'), message('26 asking prices recovered'), {'type': 'response_item', 'payload': {'type': 'reasoning', 'text': 'private thought'}}, {'type': 'response_item', 'payload': {'type': 'function_call_output', 'output': 'password=hidden'}}]
            p.write_text(''.join(json.dumps(r)+'\n' for r in records))
            w = Worker({'id': 'test', 'rollout_path': str(p), 'agent_path': '/root/prices'}, 'Prices')
            w.poll()
            self.assertEqual(w.update, '26 asking prices recovered')
            self.assertEqual(len(w.events), 1)
            with p.open('a') as f:
                f.write(json.dumps(message('Finished', 'final'))+'\n')
            w.poll()
            self.assertEqual(w.state(time.time()), 'IDLE')

    def test_terminal_control_and_credentials_are_removed(self):
        value = clean('\x1b[2Jok\x1b]0;evil\x07 token=abc password=secret Bearer abc.def https://x.test/?key=secret')
        self.assertNotIn('\x1b', value)
        self.assertNotIn('secret', value)
        self.assertNotIn('abc', value)

    def test_confirmed_and_pending_are_separate_and_resize(self):
        desk = Desk({'include_claude':False}, '/nonexistent')
        desk.run = {'baseline': {'registry': 100, 'numeric_rent': 20}, 'published_1530': {'priced_properties': 30}, 'pending_1630': {'priced': 45}}
        self.assertEqual(desk.metrics(), (100, 30, 45, 20))
        for width in (28, 48, 110, 160):
            view, _ = render(desk, width, 42)
            self.assertEqual(len(view.splitlines()), 42)
            self.assertTrue(all(columns(line) <= width for line in view.splitlines()))
        view, _ = render(desk, 110, 42)
        self.assertIn('30/100', view)
        self.assertIn('45 pending', view)

    def test_missing_index_is_visible(self):
        desk = Desk({}, '/nonexistent')
        desk.poll()
        self.assertIn('unavailable', desk.warning)

    def test_selection_stays_attached_to_worker_when_activity_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'empty.jsonl'
            path.write_text('')
            desk = Desk({}, folder)
            for i in range(10):
                w = Worker({'id': str(i), 'agent_path': '', 'rollout_path': str(path)}, f'Worker {i}')
                w.last = time.time()-i
                w.update = f'Full update for worker {i}'
                desk.workers[w.id] = w
            before = [w.id for w in desk.ordered_workers()]
            desk.workers['9'].last = time.time()+10
            self.assertEqual(before, [w.id for w in desk.ordered_workers()])
            render(desk, 110, 44, selected='7')
            visible = [w.id for w in desk.visible_workers]
            self.assertIn('7', visible)
            view, _ = render(desk, 110, 44, detail='7',selected='7')
            self.assertIn('Full update for worker 7', view)

    def test_all_scope_discovers_unrelated_team_and_new_child(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'worker.jsonl';path.write_text('')
            db = sqlite3.connect(Path(folder)/'state_5.sqlite')
            db.executescript('CREATE TABLE threads(id TEXT,title TEXT,name TEXT,agent_nickname TEXT,agent_path TEXT,rollout_path TEXT,updated_at REAL,archived INT);CREATE TABLE thread_spawn_edges(parent_thread_id TEXT,child_thread_id TEXT);')
            for key,name,lane in [('root','Collection',''),('other','Search team',''),('child','', '/root/search')]:
                db.execute('INSERT INTO threads VALUES(?,?,?,?,?,?,?,0)',(key,name,name,None,lane,str(path),time.time()))
            db.execute('INSERT INTO thread_spawn_edges VALUES(?,?)',('other','child'));db.commit()
            desk = Desk({'roots':{'root':'Collection'},'include_claude':False},os.path.relpath(folder))
            desk.discover()
            self.assertEqual(set(desk.workers),{'root','other','child'})
            self.assertEqual(desk.workers['child'].parent,'other')
            db.execute('INSERT INTO threads VALUES(?,?,?,?,?,?,?,0)',('later','','',None,'/root/late',str(path),time.time()));db.commit()
            desk.discover();self.assertIn('later',desk.workers)
            db.close()

    def test_paused_stream_holds_position_and_counts_new_updates(self):
        desk=Desk({},'/nonexistent')
        w=Worker({'id':'test','agent_path':'','rollout_path':'/nonexistent'},'Writer')
        desk.workers[w.id]=w
        w.record('Initial public progress',100)
        before,_=render(desk,120,28,anchor=150,paused=True)
        w.record('New work has arrived',200)
        after,_=render(desk,120,28,anchor=150,paused=True)
        # The selected summary can advance; the frozen stream stays on the original event.
        self.assertIn('1 NEW',after)
        self.assertIn('Initial public progress',after)
        stream=after.split('STREAMING LIVE',1)[-1].split('USAGE',1)[0]
        self.assertNotIn('New work has arrived',stream)
        live,_=render(desk,120,28)
        self.assertIn('New work has arrived',live)

    def test_wide_unicode_stays_inside_terminal_and_roster_is_available(self):
        desk=Desk({},'/nonexistent')
        w=Worker({'id':'test','agent_path':'','rollout_path':'/nonexistent'},'研究 worker')
        w.record('Research 研究 across campuses '+('界'*80),time.time());desk.workers[w.id]=w
        for width in (28,48,110):
            view,_=render(desk,width,40,roster=width<100)
            self.assertTrue(all(columns(line)<=width for line in view.splitlines()))
            self.assertIn('WORKERS',view)

    def test_unchanged_frames_do_not_repaint_or_flash(self):
        output=io.StringIO()
        with patch('sys.stdout',output):
            present('first\nsecond')
            self.assertIn('\x1b[2J',output.getvalue())
            output.seek(0);output.truncate()
            present('first\nsecond','first\nsecond')
            self.assertEqual(output.getvalue(),'')
            present('first\nchanged','first\nsecond')
            self.assertEqual(output.getvalue(),'\x1b[2;1Hchanged\x1b[K')

    def test_late_discovery_cannot_insert_into_frozen_history(self):
        desk=Desk({},'/nonexistent')
        w=Worker({'id':'first','agent_path':'','rollout_path':'/nonexistent'},'First')
        w.record('Initial readable update',100);desk.workers[w.id]=w
        anchor=frozenset(event.key for event in desk.events())
        other=Worker({'id':'late','agent_path':'','rollout_path':'/nonexistent'},'Late')
        other.record('Backfilled older update',90);desk.workers[other.id]=other
        view,_=render(desk,120,30,paused=True,anchor=anchor,selected='first')
        stream=view.split('STREAMING LIVE',1)[-1].split('USAGE',1)[0]
        self.assertIn('1 NEW',stream)
        self.assertIn('Initial readable update',stream)
        self.assertNotIn('Backfilled older update',stream)

    def test_stream_is_first_and_usage_is_pinned_at_bottom(self):
        desk=Desk({},'/nonexistent')
        for key in ('alpha','beta'):
            worker=Worker({'id':key,'agent_path':'','rollout_path':'/nonexistent'},key)
            worker.record(key+' public progress',time.time());desk.workers[key]=worker
        for width in (48,140):
            view,_=render(desk,width,40)
            self.assertIn('ALL WORKERS',view)
            self.assertNotIn('│',view)
            self.assertIn('alpha public progress',view)
            self.assertIn('beta public progress',view)
            self.assertIn('USAGE','\n'.join(view.splitlines()[-4:]))
            self.assertIn('q quit',view.splitlines()[-1])
        roster,_=render(desk,140,40,roster=True)
        self.assertIn('│',roster)

    def test_control_overview_and_panel_details_fit_both_widths(self):
        desk=Desk({},'/nonexistent')
        desk.control={'panels':[
            {'id':'queue','title':'Queue','state':'held','summary':'12 ready / 3 held','details':['A documented source hold remains in force.'],'updated_at':time.time()},
            {'id':'pc','title':'Remote PC','state':'unknown','summary':'No heartbeat configured','details':['Local Mac measurements are shown separately.']},
        ]}
        for width in (48,140):
            view,_=render(desk,width,40,dashboard=True,section=1)
            self.assertEqual(len(view.splitlines()),40)
            self.assertTrue(all(columns(line)<=width for line in view.splitlines()))
            self.assertIn('CONTROL DESK',view)
            self.assertIn('12 ready / 3 held',view)
            self.assertIn('USAGE','\n'.join(view.splitlines()[-4:]))
            detail,_=render(desk,width,40,dashboard=True,section=1,control_detail=True)
            self.assertIn('documented source hold',detail)

    def test_reused_pid_without_the_runner_command_is_not_alive(self):
        with patch('scraper_feed.subprocess.run',return_value=type('Result',(),{'returncode':0,'stdout':'python another_job.py'})()):
            self.assertFalse(runner_matches(987654321,'cloud_window.py'))


if __name__ == '__main__':
    unittest.main()
