import fcntl
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import finite_jobs as jobs


class FiniteJobsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.config = {'deadline': time.time() + 15, 'state': str(self.root / 'state'),
                       'jobs': [{'name': 'sample', 'command': [sys.executable, '-c', 'print("ok")'],
                                 'cwd': str(self.root), 'log': str(self.root / 'sample.log'),
                                 'max_attempts': 2, 'retry_seconds': 300}]}
        self.path = self.root / 'jobs.json'

    def save(self):
        self.path.write_text(json.dumps(self.config))

    def state(self):
        return jobs.previous(self.root / 'state/sample.json')

    def test_success_runs_once(self):
        self.save()
        jobs.run_job(self.path, 'sample')
        jobs.run_job(self.path, 'sample')
        self.assertEqual(self.state()['status'], 'finished')
        self.assertEqual(self.state()['attempts'], 1)
        self.assertEqual((self.root / 'sample.log').read_text().count('ok'), 1)

    def test_failure_has_cooldown_and_attempt_cap(self):
        self.config['jobs'][0]['command'] = [sys.executable, '-c', 'raise SystemExit(3)']
        self.save()
        jobs.run_job(self.path, 'sample')
        state = self.state()
        self.assertEqual(state['returncode'], 3)
        self.assertFalse(jobs.eligible(self.config, self.config['jobs'][0], state))
        state.update(attempts=2, retry_after=0)
        self.assertFalse(jobs.eligible(self.config, self.config['jobs'][0], state))

    def test_deadline_prevents_launch(self):
        self.config['deadline'] = time.time() - 1
        self.save()
        jobs.run_job(self.path, 'sample')
        self.assertFalse((self.root / 'sample.log').exists())

    def test_lock_prevents_duplicate_job(self):
        self.save()
        _, lock_path = jobs.paths(self.config, self.config['jobs'][0])
        with lock_path.open('a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            jobs.run_job(self.path, 'sample')
        self.assertFalse((self.root / 'sample.log').exists())

    def test_deadline_stops_process_group(self):
        self.config['deadline'] = time.time() + 0.3
        code = 'import subprocess,sys,time; subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"]);time.sleep(30)'
        self.config['jobs'][0]['command'] = [sys.executable, '-c', code]
        self.save()
        started = time.monotonic()
        jobs.run_job(self.path, 'sample')
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(self.state()['status'], 'deadline')
        self.assertIsNotNone(self.state()['returncode'])


if __name__ == '__main__':
    unittest.main()
