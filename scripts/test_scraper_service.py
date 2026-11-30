import os
from contextlib import closing
from pathlib import Path
import plistlib
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import scraper_service as service


class ServiceContractTests(unittest.TestCase):
    def test_stop_persists_intent_before_unloading(self):
        events = []
        with patch.object(service, 'persist_control', side_effect=lambda action: events.append(action)), \
                patch.object(service, 'launch_status', side_effect=[{'loaded': True}, {'loaded': False}]), \
                patch.object(service, 'execute', side_effect=lambda argv, **kw: events.append(argv[1])):
            service.change('stop')
        self.assertEqual(events, ['stop', 'bootout'])

    def test_pause_does_not_kill_or_restart_the_service(self):
        with patch.object(service, 'persist_control') as control, \
                patch.object(service, 'launch_status', return_value={'loaded': True}), \
                patch.object(service, 'execute') as execute:
            service.change('pause')
        control.assert_called_once_with('pause')
        execute.assert_not_called()

    def test_stop_waits_for_async_unload_before_reporting_completion(self):
        with patch.object(service, 'launch_status', side_effect=[
                {'loaded': True, 'state': 'active'},
                {'loaded': True, 'state': 'active'},
                {'loaded': False}]), patch.object(service.time, 'sleep') as sleep:
            self.assertEqual(service.wait_unloaded(service.WORKER_LABEL), {'loaded': False})
        self.assertEqual(sleep.call_count, 2)

    def test_restart_policy_preserves_caps_and_has_no_manual_cloud_window(self):
        definition = service.service_definition(service.WORKER_LABEL)
        self.assertEqual(definition['KeepAlive'], {'SuccessfulExit': False})
        self.assertTrue(definition['RunAtLoad'])
        args = definition['ProgramArguments']
        self.assertEqual(args[-5:], ['serve', '--max-requests', '500', '--max-bytes', '67108864'])
        self.assertNotIn('cloud_window.py', ' '.join(args))

    def test_existing_different_service_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / (service.WORKER_LABEL + '.plist')
            original = plistlib.dumps({'Label': service.WORKER_LABEL, 'ProgramArguments': ['another-owner']})
            path.write_bytes(original)
            with patch.object(service, 'AGENTS', root), patch.object(service, 'STATE', root), \
                    patch.object(service, 'execute') as execute:
                with self.assertRaisesRegex(RuntimeError, 'different ownership'):
                    service.install(service.WORKER_LABEL)
            self.assertEqual(path.read_bytes(), original)
            execute.assert_not_called()

    def test_recovery_changes_only_expired_unheld_claims(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'queue.sqlite'
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript('CREATE TABLE holds(host TEXT); CREATE TABLE jobs(id TEXT, host TEXT, state TEXT, attempts INTEGER, due REAL, owner TEXT, lease_until REAL); CREATE TABLE usage(attempts INTEGER, bytes INTEGER); INSERT INTO usage VALUES(11,500);')
                db.execute('INSERT INTO holds VALUES(?)', ('held.test',))
                rows = [('expired', 'ok.test', 'leased', 1, 500, 'old', 10),
                        ('active', 'ok.test', 'leased', 1, 500, 'current', 100),
                        ('held', 'held.test', 'leased', 1, 500, 'old', 10),
                        ('backoff', 'ok.test', 'retry', 1, 500, None, None),
                        ('exhausted', 'ok.test', 'leased', 3, 500, 'old', 10)]
                db.executemany('INSERT INTO jobs VALUES(?,?,?,?,?,?,?)', rows)
            self.assertEqual(service.recover_expired(path, 50), 2)
            with closing(sqlite3.connect(path)) as db, db:
                result = {r[0]: r[1:] for r in db.execute('SELECT id,state,due,owner FROM jobs')}
                self.assertEqual(db.execute('SELECT * FROM usage').fetchone(), (11, 500))
            self.assertEqual(result['expired'], ('retry', 500, None))
            self.assertEqual(result['active'], ('leased', 500, 'current'))
            self.assertEqual(result['held'], ('leased', 500, 'old'))
            self.assertEqual(result['backoff'], ('retry', 500, None))
            self.assertEqual(result['exhausted'], ('review', 500, None))


if __name__ == '__main__':
    unittest.main()
