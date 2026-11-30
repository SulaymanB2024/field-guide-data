import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

from scraper_feed_web import Dashboard


class WebTests(unittest.TestCase):
    def test_manifest_only_allows_named_owner_commands(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'actions.json';path.write_text(json.dumps({'schema':'worker-feed-actions/1','actions':{'start':{'argv':[sys.executable,'-c','pass']},'delete':{'argv':['anything']}}}));path.chmod(0o600)
            app=Dashboard({'control':{'action_manifest':str(path)}})
            self.assertEqual(set(app.manifest()),{'start'})
            path.chmod(0o666);self.assertEqual(app.manifest(),{})

    def test_action_runs_fixed_argv_and_reports_result(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);marker=root/'result';path=root/'actions.json'
            path.write_text(json.dumps({'schema':'worker-feed-actions/1','actions':{'qa':{'argv':[sys.executable,'-c',f'from pathlib import Path; Path({str(marker)!r}).write_text("ok")']}}}));path.chmod(0o600)
            app=Dashboard({'control':{'action_manifest':str(path)}})
            app.action('qa');end=time.monotonic()+3
            while app.last_action.get('state')=='running' and time.monotonic()<end:time.sleep(.02)
            self.assertEqual(app.last_action['state'],'completed');self.assertEqual(marker.read_text(),'ok')
            with self.assertRaises(ValueError):app.action('requeue')

    def test_command_interpolation_and_relative_executables_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'actions.json';path.write_text(json.dumps({'schema':'worker-feed-actions/1','actions':{'start':{'argv':['sh','-c','bad']}}}));path.chmod(0o600)
            app=Dashboard({'control':{'action_manifest':str(path)}})
            with self.assertRaises(ValueError):app.action('start')


if __name__=='__main__':unittest.main()
