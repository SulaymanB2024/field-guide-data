from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from scraper_feed_snapshot import refresh


class SnapshotTests(unittest.TestCase):
    def test_guarded_success_is_atomic_and_bounded(self):
        guard=SimpleNamespace(_transport_probe=lambda:None,command_environment=lambda:{},request=lambda purpose:nullcontext())
        calls=[]
        def runner(argv,**kwargs):
            calls.append((argv,kwargs))
            return SimpleNamespace(returncode=0,stdout=json.dumps({'collector':{},'sources':[{'id':'one'}],'daily_usage':{}}))
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'snapshot.json'
            result=refresh('https://collector.example',path,guard,runner)
            self.assertEqual(result['page_sources'],1)
            self.assertIn('checked_at',json.loads(path.read_text()))
            self.assertEqual(calls[0][1]['timeout'],18)
            self.assertEqual(calls[0][1]['env']['NODE_USE_ENV_PROXY'],'1')

    def test_failed_refresh_preserves_last_snapshot(self):
        guard=SimpleNamespace(_transport_probe=True,command_environment=lambda:{},request=lambda purpose:nullcontext())
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'snapshot.json';path.write_text('previous')
            with self.assertRaises(RuntimeError):
                refresh('https://collector.example',path,guard,lambda *a,**k:SimpleNamespace(returncode=1,stdout=''))
            self.assertEqual(path.read_text(),'previous')

    def test_unconfigured_route_and_credentials_are_rejected(self):
        with self.assertRaises(PermissionError):
            refresh('https://collector.example',Path('/unused'),SimpleNamespace())
        with self.assertRaises(ValueError):
            refresh('https://user:pass@collector.example',Path('/unused'),SimpleNamespace())


if __name__=='__main__':unittest.main()
