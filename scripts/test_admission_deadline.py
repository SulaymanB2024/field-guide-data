"""Local deadline boundaries; all leases/state/sockets are isolated test doubles."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.error

import bounded_http as bounded
import network_guard as guard


def healthy():
    return {'ready': True, 'pid': 0, 'load_1m': 0, 'headroom': 1000, 'rss_bytes': 1024}


class Connection:
    def __init__(self, *args, **kwargs):
        pass

    def set_tunnel(self, *args):
        pass

    def request(self, *args, **kwargs):
        self._create_connection(('unused.test', 443))

    def close(self):
        pass


class DeadlineClassificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.url = 'https://public.test/source'
        (self.root / 'allowed-small.json').write_text(json.dumps({'urls': [self.url]}))
        self.env = patch.dict(os.environ, {'FG_NET_GUARD_STATE': str(self.root), 'FG_NET_GUARD_DEADLINE': '0'})
        self.env.start()
        self.previous = {'transport_failures': 1, 'small_started_at': 123.0, 'captured_bytes': 0}
        guard.save_state(self.root, self.previous)

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def assert_no_false_outage(self, expected=None):
        state = guard.load_state(self.root)
        expected = self.previous if expected is None else expected
        self.assertEqual(state['transport_failures'], expected['transport_failures'])
        self.assertEqual(state.get('cooldown_until'), expected.get('cooldown_until'))
        self.assertEqual(state['small_started_at'], expected['small_started_at'])
        self.assertEqual(state['captured_bytes'], 0)
        self.assertIsNone(state['holder'])

    def test_budget_expires_after_admission_before_transaction_setup(self):
        with patch.object(bounded.http.client, 'HTTPSConnection') as connection:
            with self.assertRaises(TimeoutError):
                with guard.request('bounded-source', probe=healthy, _small_url=self.url):
                    with patch.dict(os.environ, {'FG_NET_GUARD_DEADLINE': str(time.time() - 1)}):
                        bounded._transaction(self.url, 'GET', 1024)
            connection.assert_not_called()
        self.assert_no_false_outage()

    def test_budget_expires_before_proxy_connect_without_source_io(self):
        with patch.object(bounded, '_deadline', return_value=time.monotonic() - 1), \
                patch.object(bounded.http.client, 'HTTPSConnection', Connection), \
                patch.object(bounded.socket, 'socket') as socket:
            with self.assertRaises(TimeoutError):
                with guard.request('bounded-source', probe=healthy, _small_url=self.url):
                    bounded._transaction(self.url, 'GET', 1024)
            socket.return_value.connect.assert_not_called()
        self.assert_no_false_outage()

    def test_expired_cooldown_is_not_renewed_by_a_local_budget(self):
        self.previous.update(transport_failures=2, cooldown_until=time.time() - 10)
        guard.save_state(self.root, self.previous)
        with self.assertRaises(TimeoutError):
            with guard.request('bounded-source', probe=healthy, _small_url=self.url):
                with patch.dict(os.environ, {'FG_NET_GUARD_DEADLINE': str(time.time() - 1)}):
                    bounded._deadline()
        self.assert_no_false_outage()

    def test_wrapped_known_pre_io_deadline_does_not_become_an_outage(self):
        with self.assertRaises(urllib.error.URLError):
            with guard.request('bounded-source', probe=healthy, _small_url=self.url):
                try:
                    with patch.dict(os.environ, {'FG_NET_GUARD_DEADLINE': str(time.time() - 1)}):
                        bounded._deadline()
                except TimeoutError as error:
                    raise urllib.error.URLError(error) from error
        self.assert_no_false_outage()

    def test_waiting_job_deadline_preserves_an_active_cooldown(self):
        now = [1000.0]
        self.previous.update(transport_failures=2, cooldown_until=1100.0)
        guard.save_state(self.root, self.previous)
        with patch.object(guard.time, 'time', side_effect=lambda: now[0]), \
                patch.object(guard.time, 'sleep', side_effect=lambda duration: now.__setitem__(0, now[0] + duration)), \
                patch.dict(os.environ, {'FG_NET_GUARD_DEADLINE': '1002'}):
            with self.assertRaisesRegex(TimeoutError, 'Overnight network deadline'):
                with guard.request('waiting-job', probe=healthy):
                    self.fail('Cooldown should prevent admission')
        state = guard.load_state(self.root)
        self.assertEqual(state['transport_failures'], 2)
        self.assertEqual(state['cooldown_until'], 1100.0)
        self.assertEqual(state.get('attempts', 0), 0)

    def test_real_proxy_connect_timeout_still_trips_the_existing_circuit(self):
        with patch.object(bounded, '_deadline', side_effect=lambda: time.monotonic() + 10), \
                patch.object(bounded.http.client, 'HTTPSConnection', Connection), \
                patch.object(bounded.socket, 'socket') as socket:
            socket.return_value.connect.side_effect = TimeoutError('actual proxy connect timed out')
            with self.assertRaises(TimeoutError):
                with guard.request('bounded-source', probe=healthy, _small_url=self.url):
                    bounded._transaction(self.url, 'GET', 1024)
            socket.return_value.connect.assert_called_once()
        state = guard.load_state(self.root)
        self.assertEqual(state['transport_failures'], 2)
        self.assertGreater(state['cooldown_until'], time.time() + 295)
        self.assertGreater(state['small_started_at'], self.previous['small_started_at'])


if __name__ == '__main__':
    unittest.main()
