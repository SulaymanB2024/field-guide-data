import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import network_guard as guard


def healthy():
    return {'ready': True, 'pid': 0, 'load_1m': 0, 'headroom': 1000, 'rss_bytes': 1024}


def contender(directory, events, crash=False):
    os.environ['FG_NET_GUARD_STATE'] = directory
    with guard.request('test', probe=healthy):
        events.put(('entered', time.monotonic()))
        if crash:
            os._exit(0)
        time.sleep(0.08)
        events.put(('left', time.monotonic()))


class GuardTests(unittest.TestCase):
    def test_fast_dispatch_override_keeps_default_and_a_positive_spacing(self):
        with patch.dict(os.environ,{'FG_NET_GUARD_SPACING':'0.15'}):self.assertEqual(guard.request_spacing(),0.15)
        with patch.dict(os.environ,{'FG_NET_GUARD_SPACING':'-1'}):self.assertEqual(guard.request_spacing(),0.1)
        with patch.dict(os.environ,{'FG_NET_GUARD_SPACING':'invalid'}):self.assertEqual(guard.request_spacing(),1.0)
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'FG_NET_GUARD_STATE': self.temp.name, 'FG_NET_GUARD_DEADLINE': '0'})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_separate_processes_do_not_overlap(self):
        ctx = multiprocessing.get_context('spawn')
        events = ctx.Queue()
        children = [ctx.Process(target=contender, args=(self.temp.name, events)) for _ in range(2)]
        for child in children:
            child.start()
        for child in children:
            child.join(8)
            self.assertEqual(child.exitcode, 0)
        order = [events.get(timeout=1)[0] for _ in range(4)]
        self.assertEqual(order, ['entered', 'left', 'entered', 'left'])

    def test_dead_process_releases_lease(self):
        ctx = multiprocessing.get_context('spawn')
        events = ctx.Queue()
        child = ctx.Process(target=contender, args=(self.temp.name, events, True))
        child.start()
        child.join(5)
        self.assertEqual(child.exitcode, 0)
        with guard.request('after-crash', probe=healthy):
            pass

    def test_nested_wrapper_does_not_deadlock(self):
        with guard.request('outer', probe=healthy):
            with guard.request('inner', probe=healthy):
                pass
        self.assertEqual(guard.load_state(Path(self.temp.name))['attempts'], 1)

    def test_transport_failures_share_five_minute_cooldown(self):
        for _ in range(2):
            with self.assertRaises(TimeoutError):
                with guard.request('timeout', probe=healthy):
                    raise TimeoutError('TLS handshake timed out')
        state = guard.load_state(Path(self.temp.name))
        self.assertEqual(state['transport_failures'], 2)
        self.assertGreater(state['cooldown_until'], time.time() + 295)

    def test_normal_http_error_does_not_trip_shared_circuit(self):
        with self.assertRaises(guard.urllib.error.HTTPError):
            with guard.request('missing', probe=healthy):
                raise guard.urllib.error.HTTPError('https://example.com', 404, 'missing', {}, None)
        self.assertEqual(guard.load_state(Path(self.temp.name))['transport_failures'], 0)

    def test_source_certificate_error_does_not_trip_shared_circuit(self):
        import ssl
        certificate = ssl.SSLCertVerificationError(1, 'source certificate verification failed')
        wrapped = ConnectionError('wrapped source certificate')
        wrapped.__cause__ = certificate
        for error in (certificate, wrapped, guard.urllib.error.URLError(certificate)):
            with self.subTest(kind=type(error).__name__), self.assertRaises(type(error)):
                with guard.request('source-tls', probe=healthy):
                    raise error
            self.assertEqual(guard.load_state(Path(self.temp.name)).get('transport_failures', 0), 0)

    def test_unhealthy_capacity_and_deadline_are_respected(self):
        self.assertTrue(guard.unavailable({**healthy(), 'ready': False}))
        self.assertTrue(guard.unavailable({**healthy(), 'headroom': 10}))
        self.assertTrue(guard.unavailable({**healthy(), 'load_1m': 100}))
        self.assertTrue(guard.unavailable({**healthy(), 'rss_bytes': 2**30}))
        self.assertTrue(guard.unavailable({**healthy(), 'rss_bytes': None}))
        self.assertTrue(guard.unavailable({**healthy(), 'headroom': None}))
        with patch.dict(os.environ, {'FG_NET_GUARD_DEADLINE': '1'}):
            with self.assertRaises(TimeoutError):
                with guard.request('too-late', probe=healthy):
                    self.fail('deadline allowed outbound work')

    def test_only_registered_bounded_sources_can_enter_under_high_load(self):
        url='https://source.example/printed-api'
        with self.assertRaises(PermissionError):
            with guard.request('not-registered',probe=healthy,_small_url=url):
                self.fail('unregistered source entered')
        Path(self.temp.name,'allowed-small.json').write_text(json.dumps({'urls':[url]}))
        with guard.request('bounded-source',probe=lambda:{**healthy(),'load_1m':100},_small_url=url):
            self.assertTrue(guard.load_state(Path(self.temp.name))['small_started_at'])
        self.assertTrue(guard.unavailable({**healthy(),'load_1m':100}))

    def test_small_pacing_releases_the_cross_process_lease(self):
        root=Path(self.temp.name)
        url='https://source.example/printed-api'
        (root/'allowed-small.json').write_text(json.dumps({'urls':[url]}))
        guard.save_state(root,{'small_started_at':time.time()})
        def pacing_pause(seconds):
            import fcntl
            with (root/'outbound.lock').open('a+') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            raise TimeoutError('test stops after proving lease released')
        with patch.object(guard.time,'sleep',pacing_pause),self.assertRaises(TimeoutError):
            with guard.request('bounded-source',probe=lambda:{**healthy(),'load_1m':100},_small_url=url):
                self.fail('second small request entered before global cadence')

    def test_bounded_transfer_checks_size_and_post_health(self):
        for size in (-1, 8 * 1024 * 1024 + 1, '8', True):
            with self.subTest(size=size), self.assertRaises(ValueError):
                with guard.request('transfer', probe=healthy, _transfer_bytes=size):
                    self.fail('invalid transfer size accepted')
        with guard.request('transfer', probe=lambda:{**healthy(),'load_1m':100}, _transfer_bytes=1024) as ticket:
            self.assertEqual(ticket['bytes'], 1024)
        state = guard.load_state(Path(self.temp.name))
        self.assertEqual(state['captured_bytes'], 1024)
        self.assertTrue(state['transfer_last_health']['ready'])

    def test_transfer_suspends_if_post_health_lost_or_upload_times_out(self):
        metrics = iter([healthy(), {**healthy(), 'ready': False}])
        with guard.request('transfer', probe=lambda:next(metrics), _transfer_bytes=1):
            pass
        self.assertTrue(guard.load_state(Path(self.temp.name))['transfer_paused'])
        guard.save_state(Path(self.temp.name), {})
        with self.assertRaises(TimeoutError):
            with guard.request('transfer', probe=healthy, _transfer_bytes=1):
                raise TimeoutError('upload timed out')
        self.assertTrue(guard.load_state(Path(self.temp.name))['transfer_paused'])

    def test_transfer_reserves_a_source_minute_and_releases_lease(self):
        root = Path(self.temp.name)
        guard.save_state(root, {'transfer_started_at':time.time()})
        def stop_after_pause(seconds):
            import fcntl
            with (root/'outbound.lock').open('a+') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            raise TimeoutError('verified no lease held while reserving source minute')
        with patch.object(guard.time,'sleep',stop_after_pause), self.assertRaises(TimeoutError):
            with guard.request('transfer',probe=healthy,_transfer_bytes=1):
                self.fail('second transfer started inside source reservation')

    def test_cached_fixed_exit_control_uses_no_data_minute_or_error_reset(self):
        root = Path(self.temp.name)
        started = time.time()
        guard.save_state(root, {'small_started_at':started, 'transport_failures':1})
        with patch.object(guard.time,'sleep',side_effect=AssertionError('proof consumed data pacing')):
            with guard.request('fixed-exit-check',probe=lambda:{**healthy(),'load_1m':100},
                               _small_url='https://am.i.mullvad.net/json'):
                pass
        state = guard.load_state(root)
        self.assertEqual(state['small_started_at'], started)
        self.assertEqual(state['transport_failures'], 1)

    def test_failed_proof_has_its_own_shared_cooldown(self):
        root = Path(self.temp.name)
        with self.assertRaises(RuntimeError):
            with guard.request('fixed-exit-check',probe=healthy,_small_url='https://am.i.mullvad.net/json'):
                raise RuntimeError('negative fixed-exit proof')
        state = guard.load_state(root)
        self.assertGreater(state['attestation_cooldown_until'],time.time()+59)
        self.assertEqual(state.get('small_started_at',0),0)

    def test_only_pre_source_stale_proof_releases_the_data_slot(self):
        import ssl
        import urllib.error
        from bounded_http import AttestationUnavailable
        root = Path(self.temp.name)
        url = 'https://source.example/known-public-source'
        (root / 'allowed-small.json').write_text(json.dumps({'urls': [url]}))
        cases = [
            (AttestationUnavailable('fixed-exit attestation is stale'), 100.),
            (TimeoutError('source timed out'), 1000.),
            (ssl.SSLCertVerificationError('source certificate failed'), 1000.),
            (urllib.error.HTTPError(url, 403, 'Forbidden', None, None), 1000.),
            (None, 1000.),
        ]
        for error, expected_start in cases:
            with self.subTest(error=type(error).__name__):
                guard.save_state(root, {'small_started_at': 100., 'finished_at': 100.,
                                       'transport_failures': 0})
                with patch.object(guard.time, 'time', return_value=1000.):
                    try:
                        with guard.request('small-source', _small_url=url,
                                           probe=lambda: {**healthy(), 'load_1m': 32}):
                            if error is not None:
                                raise error
                    except Exception as raised:
                        self.assertIs(raised, error)
                state = guard.load_state(root)
                self.assertEqual(state['small_started_at'], expected_start)
                self.assertEqual(state['attempts'], 1)
                self.assertEqual(state.get('captured_bytes', 0), 0)


if __name__ == '__main__':
    unittest.main()
