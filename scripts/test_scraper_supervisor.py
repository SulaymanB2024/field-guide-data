import gzip
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import types
import unittest
import zipfile
from unittest.mock import patch

import scraper_supervisor as s
from scraper_bulk import ipeds_cost


HTML = b'<html><body><section><table><tr><th>Course</th><th>Average GPA</th></tr><tr><td>ABC 101</td><td>3.42</td></tr></table></section></body></html>'


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root / 'workspace'
        self.project.mkdir()
        self.patcher = patch.object(s, 'PROJECT', self.project)
        self.patcher.start()
        self.d = s.connect(self.root)

    def tearDown(self):
        self.d.close()
        self.patcher.stop()
        self.temp.cleanup()

    def capture(self, i=1, url='https://university.edu/grades/', raw=HTML, **extra):
        path = self.project / f'{i}.gz'
        path.write_bytes(gzip.compress(raw))
        row = dict(id=i, url=url, sha=s.digest(raw), captured_at=s.clock(), archive_at=None,
                   raw_path=str(path), complete=1, category='academics', meta='{}', state='ready') | extra
        with self.d:
            self.d.execute('INSERT INTO captures(id,url,sha,captured_at,archive_at,raw_path,complete,category,meta,state) VALUES(:id,:url,:sha,:captured_at,:archive_at,:raw_path,:complete,:category,:meta,:state)', row)
        return self.d.execute('SELECT * FROM captures WHERE id=?', (i,)).fetchone()

    def decision(self, row, **extra):
        return dict(action='table_adapter', reason='Published course averages with original headers',
                    selector=s.tables(HTML)[0]['selector'], expected_headers=['Course', 'Average GPA'],
                    url_prefix=row['url']) | extra

    def register(self, row):
        s.issue(self.d, row, 'missing_adapter', HTML)
        job = s.claim_issue(self.d, 'agent')
        s.apply_decision(self.d, job, self.decision(row), 'agent')
        return job

    def test_listing_adapter_uses_validated_raw_and_preserves_unmatched_routes(self):
        url = "https://700river.com/floorplans/unit-" + "a" * 32 + "/"
        raw = (b'<html><body>#45 | Lease <section>#45 1 bed 1 bath 600 sq. ft. Floorplan A1 '
               b'Floor 4 Available Now $1,040 /mo* 12 months $1,000 Base Rent</section></body></html>')
        row = self.capture(1, url, raw, category='offers')
        s.extraction(self.d, row, raw, schedule_refresh=False)
        s.extraction(self.d, self.capture(2, url, raw, category='offers'), raw, schedule_refresh=False)
        self.assertEqual(self.d.execute("SELECT count(*) FROM records").fetchone()[0], 1)
        self.assertEqual(self.d.execute("SELECT count(*) FROM source_records").fetchone()[0], 2)
        self.assertEqual(self.d.execute("SELECT count(*) FROM refresh_sources").fetchone()[0], 0)
        observation = self.d.execute("SELECT * FROM source_records LIMIT 1").fetchone()
        self.assertEqual(observation['adapter'], 'public-listing')
        self.assertEqual(json.loads(observation['record_json'])['base_rent'], '$1,000')
        other = self.capture(3, url, b"<html>Removed</html>", category='offers')
        s.extraction(self.d, other, b"<html>Removed</html>")
        self.assertEqual(self.d.execute("SELECT state FROM captures WHERE id=3").fetchone()[0], 'needs_adapter')

    def test_listing_adapter_does_not_claim_archives_or_incomplete_documents(self):
        url = "https://700river.com/floorplans/unit-" + "a" * 32 + "/"
        raw = (b'<html><body>#45 | Lease <section>#45 1 bed 1 bath 600 sq. ft. Floorplan A1 '
               b'Floor 4 Available Now $1,040 /mo* 12 months $1,000 Base Rent</section></body></html>')
        for i, flags in enumerate((dict(complete=0), dict(archive_at="2026-01-01T00:00:00Z")), 1):
            row = self.capture(i, url, raw, category='offers', **flags)
            s.extraction(self.d, row, raw)
        self.assertEqual(self.d.execute("SELECT count(*) FROM records").fetchone()[0], 0)

    def test_two_captures_share_one_extraction_but_keep_both_source_clocks(self):
        first = self.capture(captured_at='2026-12-01T12:00:00+00:00')
        self.register(first)
        s.extraction(self.d, first, HTML)
        second = self.capture(2, captured_at='2026-12-02T12:00:00+00:00')
        s.extraction(self.d, second, HTML)
        self.assertEqual(self.d.execute('SELECT count(*) FROM records').fetchone()[0], 1)
        self.assertEqual(self.d.execute('SELECT count(*) FROM extractions').fetchone()[0], 1)
        self.assertEqual(self.d.execute('SELECT count(*) FROM source_records').fetchone()[0], 2)
        record = json.loads(self.d.execute('SELECT record_json FROM records').fetchone()[0])
        self.assertEqual(record['raw_record']['values'], ['ABC 101', '3.42'])
        self.assertEqual(self.d.execute('SELECT capture_id FROM refresh_sources').fetchone()[0], 2)

    def test_changed_table_headers_fail_instead_of_shifting_columns(self):
        row = self.capture()
        self.register(row)
        raw = HTML.replace(b'Average GPA', b'Course Grade Count')
        with self.assertRaisesRegex(ValueError, 'headers changed'):
            s.extraction(self.d, self.capture(2, raw=raw), raw)
        self.assertEqual(self.d.execute('SELECT count(*) FROM records').fetchone()[0], 0)

    def test_reviewed_table_shape_is_reused_without_another_agent_call(self):
        one = self.capture()
        self.register(one)
        two = self.capture(2, url='https://university.edu/grades/term2/')
        s.extraction(self.d, two, HTML)
        self.assertEqual(self.d.execute('SELECT count(*) FROM issues').fetchone()[0], 1)
        self.assertEqual(self.d.execute('SELECT state FROM captures WHERE id=2').fetchone()[0], 'extracted')

    def test_reused_shape_parses_once_and_obeys_offline_refresh_setting(self):
        self.register(self.capture())
        row = self.capture(2, url='https://university.edu/grades/another/')
        import bs4
        constructor = bs4.BeautifulSoup.__init__
        calls = []

        def counted(*args, **kwargs):
            calls.append(True)
            return constructor(*args, **kwargs)

        with patch.object(bs4.BeautifulSoup, '__init__', counted):
            s.extraction(self.d, row, HTML, schedule_refresh=False)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.d.execute('SELECT count(*) FROM refresh_sources').fetchone()[0], 0)
        self.assertEqual(self.d.execute('SELECT count(*) FROM source_records').fetchone()[0], 1)

    def test_reuse_rejects_different_raw_bytes_before_registration(self):
        self.register(self.capture())
        row = self.capture(2, url='https://university.edu/grades/another/')
        with self.assertRaisesRegex(ValueError, 'Source changed'):
            s.extraction(self.d, row, HTML.replace(b'3.42', b'4.0'))
        self.assertEqual(self.d.execute('SELECT count(*) FROM adapters').fetchone()[0], 1)
        self.assertEqual(self.d.execute('SELECT count(*) FROM records').fetchone()[0], 0)

    def test_compatible_and_merged_tables_cannot_poison_each_others_groups(self):
        merged = HTML.replace(b'<td>ABC 101</td>', b'<td rowspan="2">ABC 101</td>')
        s.extraction(self.d, self.capture(raw=merged), merged)
        s.extraction(self.d, self.capture(2, url='https://university.edu/two'), HTML)
        self.assertEqual(dict(self.d.execute('SELECT state,count(*) FROM issues GROUP BY state')),
                         {'engineering': 1, 'ready': 1})

    def test_oversized_first_table_preserves_later_compatible_witnesses(self):
        preview = s.tables(HTML)
        large = dict(preview[0], headers=['☀' * 3000])
        brief = {'url': 'https://university.edu'}
        picked = s.evidence_tables(brief, [large, *preview])
        self.assertEqual(picked, preview)
        self.assertLessEqual(len(s.packed(dict(brief, tables=picked)).encode()), 8000)
        self.assertEqual(len(s.evidence_tables(brief, preview * 7)), 6)
        self.assertEqual(s.evidence_tables({'url': '☀'*3000}, preview), [])

    def test_no_classifier_call_when_all_witnesses_exceed_budget(self):
        raw = HTML.replace(b'Course', b'x' * 8100)
        row = self.capture(raw=raw)
        s.extraction(self.d, row, raw)
        with patch.object(s.subprocess, 'Popen') as process:
            self.assertTrue(s.run_agent(self.d, self.root))
            process.assert_not_called()
        self.assertEqual(self.d.execute('SELECT state,attempts FROM issues').fetchone()[:], ('engineering', 0))

    def test_table_decision_requires_evidence_from_the_presented_brief(self):
        row = self.capture()
        s.issue(self.d, row, 'missing_adapter', HTML)
        job = s.claim_issue(self.d, 'agent')
        with self.assertRaisesRegex(ValueError, 'agent brief'):
            s.apply_decision(self.d, job, self.decision(row), 'agent', evidence=[])
        with self.assertRaisesRegex(ValueError, 'Non-table'):
            s.apply_decision(self.d, job, self.decision(row, action='defer'), 'agent')
        with self.assertRaisesRegex(ValueError, 'table fields'):
            s.apply_decision(self.d, job, self.decision(row, expected_headers=[1]), 'agent')
        self.assertEqual(self.d.execute('SELECT count(*) FROM adapters').fetchone()[0], 0)

    def test_stale_claim_cannot_wake_an_already_extracted_sample(self):
        row = self.capture()
        s.issue(self.d, row, 'missing_adapter', HTML)
        job = s.claim_issue(self.d, 'agent')
        with self.d:
            self.d.execute("UPDATE captures SET state='extracted' WHERE id=1")
        with self.assertRaisesRegex(ValueError, 'sample'):
            s.apply_decision(self.d, job, self.decision(row), 'agent')
        self.assertEqual(self.d.execute('SELECT state FROM captures').fetchone()[0], 'extracted')

    def test_deferrals_are_atomic_scoped_and_apply_to_future_matches(self):
        for i in range(1, 4):
            row = self.capture(i, url=f'https://university.edu/grades/{i}/')
            s.extraction(self.d, row, HTML)
        diff = HTML.replace(b'Average GPA', b'Hours')
        s.extraction(self.d, self.capture(4, raw=diff), diff)
        with self.d:
            self.d.execute("UPDATE captures SET state='error',error='preserve' WHERE id=3")
            self.d.execute("UPDATE issues SET due=? WHERE sample_id=4", (time.time()+600,))
        job = s.claim_issue(self.d, 'agent')
        decision = dict(action='defer', reason='Navigation', selector='', expected_headers=[], url_prefix='')
        s.apply_decision(self.d, job, decision, 'agent')
        s.extraction(self.d, self.capture(5), HTML)
        self.assertEqual(dict(self.d.execute('SELECT id,state FROM captures')),
                         {1:'deferred', 2:'deferred', 3:'error', 4:'needs_adapter', 5:'deferred'})
        self.assertEqual(self.d.execute('SELECT error FROM captures WHERE id=3').fetchone()[0], 'preserve')

    def test_legacy_backfill_requires_a_matching_defer_decision(self):
        for i in range(1, 6):
            row = self.capture(i, url=f'https://university.edu/grades/{i}/')
            s.extraction(self.d, row, HTML)
        with self.d:
            self.d.execute("UPDATE issues SET state='deferred',decision=?", (s.packed({'action':'defer'}),))
            self.d.execute("UPDATE captures SET issue_id='other' WHERE id=2")
            self.d.execute("INSERT INTO issues(id,state,kind,decision) VALUES('other','deferred','missing_adapter','{}')")
            self.d.execute("UPDATE captures SET state='extracted',extraction_key='saved' WHERE id=3")
            self.d.execute("UPDATE captures SET state='error',error='do not touch' WHERE id=4")
            self.d.execute("UPDATE captures SET state='ready' WHERE id=5")
            s.set_setting(self.d, 'deferred_cohorts', '0')
        for _ in range(2):
            other = s.connect(self.root)
            try:
                self.assertEqual(dict(other.execute('SELECT id,state FROM captures')),
                                 {1:'deferred', 2:'needs_adapter', 3:'extracted', 4:'error', 5:'ready'})
            finally:
                other.close()

    def test_repair_wakes_only_its_matching_source_shape(self):
        one = self.capture()
        s.issue(self.d, one, 'missing_adapter', HTML)
        job = s.claim_issue(self.d, 'agent')
        different = HTML.replace(b'Average GPA', b'Credits')
        two = self.capture(2, url='https://university.edu/grades/other/', raw=different)
        s.extraction(self.d, two, different)
        three = self.capture(3, url='https://university.edu/grades/same/')
        s.extraction(self.d, three, HTML)
        s.apply_decision(self.d, job, self.decision(one), 'agent')
        self.assertEqual(self.d.execute('SELECT state FROM captures WHERE id=2').fetchone()[0], 'needs_adapter')
        self.assertEqual(self.d.execute('SELECT state FROM captures WHERE id=3').fetchone()[0], 'ready')

    def test_failed_install_rolls_back_adapter_and_leased_decision_together(self):
        row = self.capture()
        s.issue(self.d, row, 'missing_adapter', HTML)
        job = s.claim_issue(self.d, 'agent')
        real = s.install_table

        def fail(*args):
            real(*args)
            raise RuntimeError('Simulated interruption')

        with patch.object(s, 'install_table', fail), self.assertRaises(RuntimeError):
            s.apply_decision(self.d, job, self.decision(row), 'agent')
        self.assertEqual(self.d.execute('SELECT count(*) FROM adapters').fetchone()[0], 0)
        self.assertEqual(self.d.execute('SELECT state FROM issues').fetchone()[0], 'leased')

    def test_merged_cells_need_a_specific_adapter(self):
        raw = HTML.replace(b'<td>ABC 101</td>', b'<td rowspan="2">ABC 101</td>')
        with self.assertRaisesRegex(ValueError, 'merged-cell'):
            s.table_rows(raw, 'table', ['Course', 'Average GPA'])

    def test_incompatible_table_is_routed_to_code_work_without_a_model_call(self):
        raw = HTML.replace(b'<td>ABC 101</td>', b'<td rowspan="2">ABC 101</td>')
        row = self.capture(raw=raw)
        s.issue(self.d, row, 'missing_adapter', raw)
        self.assertEqual(self.d.execute('SELECT state FROM issues').fetchone()[0], 'engineering')
        with self.d:self.d.execute("UPDATE issues SET state='ready'")
        with patch.object(s.subprocess, 'Popen') as process:
            self.assertTrue(s.run_agent(self.d, self.root))
            process.assert_not_called()
        self.assertEqual(self.d.execute('SELECT state,attempts FROM issues').fetchone()[:], ('engineering', 0))

    def test_nested_tables_are_not_emitted_as_parent_rows(self):
        raw = b'<table id="outer"><tr><th>A</th></tr><tr><td><table><tr><td>Nested</td></tr></table></td></tr></table>'
        with self.assertRaisesRegex(ValueError, 'Nested tables'):
            s.table_rows(raw, '#outer', ['A'])

    def test_preview_selector_identifies_the_right_table_across_parents(self):
        raw = HTML.replace(b'</section>', b'</section><section><table><tr><th>Fee</th></tr><tr><td>$12</td></tr></table></section>')
        previews = s.tables(raw)
        self.assertEqual(len(previews), 2)
        rows = s.table_rows(raw, previews[1]['selector'], ['Fee'])
        self.assertEqual(rows[0]['raw_record']['values'], ['$12'])

    def test_body_hash_and_size_are_verified_before_extraction(self):
        row = self.capture(sha='bad')
        with self.assertRaisesRegex(ValueError, 'SHA mismatch'):
            s.read_body(row)
        row = self.capture(2, raw=b'x' * 128)
        with patch.object(s, 'LIMIT', 64), self.assertRaises(ValueError):
            s.read_body(row)

    def test_exception_is_grouped_and_leased_once(self):
        one = self.capture()
        two = self.capture(2, url='https://university.edu/grades/term2/')
        s.issue(self.d, one, 'missing_adapter', HTML)
        s.issue(self.d, two, 'missing_adapter', HTML)
        with s.connect(self.root) as other:
            job = s.claim_issue(self.d, 'one')
            self.assertIsNone(s.claim_issue(other, 'two'))
        self.assertEqual(job['occurrences'], 2)
        with self.assertRaisesRegex(ValueError, 'lease'):
            s.apply_decision(self.d, job, self.decision(one), 'wrong-owner')

    def test_expired_agent_cannot_install_a_parser(self):
        row = self.capture()
        s.issue(self.d, row, 'missing_adapter', HTML)
        job = s.claim_issue(self.d, 'old', now=0)
        s.claim_issue(self.d, 'new')
        with self.assertRaisesRegex(ValueError, 'lease'):
            s.apply_decision(self.d, job, self.decision(row), 'old')

    def test_agent_cannot_widen_scope_or_execute_an_arbitrary_action(self):
        row = self.capture()
        s.issue(self.d, row, 'missing_adapter', HTML)
        job = s.claim_issue(self.d, 'agent')
        for change in ({'url_prefix': 'https://university.edu/'}, {'action': 'run_shell'}):
            with self.assertRaises(ValueError):
                s.apply_decision(self.d, job, self.decision(row, **change), 'agent')
        self.assertEqual(self.d.execute('SELECT count(*) FROM adapters').fetchone()[0], 0)

    def test_archive_extraction_retains_history_without_scheduling_live_refresh(self):
        row = self.capture(url='https://web.archive.org/web/20200101000000id_/https://university.edu/grades/', archive_at='2020-01-01T00:00:00+00:00')
        self.register(row)
        s.extraction(self.d, row, HTML)
        self.assertEqual(self.d.execute('SELECT archive_at FROM source_records').fetchone()[0], row['archive_at'])
        self.assertEqual(self.d.execute('SELECT count(*) FROM refresh_sources').fetchone()[0], 0)
        self.assertEqual(s.original_url(row['url']), 'https://university.edu/grades/')

    def test_native_adapter_preserves_source_nulls(self):
        row = self.capture(url='https://sightmap.com/app/api/v1/test/sightmaps/1', raw=b'{"data":{}}')
        parsed = [{'record_type': 'sightmap_unit', 'source_pointer': '/data/units/0', 'amount': 1500, 'price_basis': None, 'payment_period': None, 'raw_record': {'price': 1500}}]
        with patch.object(s, 'native_version', return_value='fixture-v1'), patch.object(s, 'native_extract', return_value=parsed):
            s.extraction(self.d, row, b'{"data":{}}')
        actual = json.loads(self.d.execute('SELECT record_json FROM records').fetchone()[0])
        self.assertIsNone(actual['price_basis'])
        self.assertIsNone(actual['payment_period'])
        self.assertEqual(self.d.execute('SELECT hours FROM refresh_sources').fetchone()[0], 24)

    def test_native_version_is_pinned_to_the_compiled_implementation(self):
        adapter = self.project / 'adapters.py'
        adapter.write_text('def extract(raw,url): return [1]\n')
        (self.project / 'sightmap_expenses.py').write_text('def extract(data): return []\n')
        with patch.object(s, 'ADAPTER_ROOT', self.project), patch.object(s, 'NATIVE', None), patch.dict('sys.modules'):
            old = s.native_version()
            adapter.write_text('def extract(raw,url): return [2]\n')
            self.assertEqual(s.native_version(), old)
            self.assertEqual(s.native_extract(b'', ''), [1])
            s.NATIVE = None
            self.assertNotEqual(s.native_version(), old)
            self.assertEqual(s.native_extract(b'', ''), [2])

    def test_refresh_only_requeues_completed_unheld_sources(self):
        with sqlite3.connect(self.root / 'queue.sqlite') as q:
            q.executescript('CREATE TABLE jobs(url TEXT,host TEXT,state TEXT,attempts INT,due REAL,last_error TEXT,quality_category TEXT,priority INT); CREATE TABLE holds(host TEXT); CREATE TABLE usage(attempts INT,bytes INT); INSERT INTO usage VALUES(17,30); INSERT INTO holds VALUES("held.edu");')
            for host, state in [('done.edu', 'done'), ('held.edu', 'done'), ('retry.edu', 'retry'), ('excluded.edu', 'done')]:
                url = f'https://{host}/grades'
                q.execute('INSERT INTO jobs VALUES(?,?,?,3,10,"old","academics",6)', (url, host, state))
                with self.d:
                    self.d.execute('INSERT INTO refresh_sources VALUES(?,1,0,24,"waiting")', (url,))
            q.execute("UPDATE jobs SET quality_category='excluded' WHERE host='excluded.edu'")
        self.assertEqual(s.refresh(self.d, self.root), 1)
        with sqlite3.connect(self.root / 'queue.sqlite') as q:
            self.assertEqual(q.execute('SELECT state,attempts FROM jobs WHERE host="done.edu"').fetchone(), ('ready', 0))
            self.assertEqual(q.execute('SELECT priority FROM jobs WHERE host="done.edu"').fetchone()[0], 0)
            self.assertEqual(q.execute('SELECT state,attempts FROM jobs WHERE host="held.edu"').fetchone(), ('done', 3))
            self.assertEqual(q.execute('SELECT state,attempts FROM jobs WHERE host="retry.edu"').fetchone(), ('retry', 3))
            self.assertEqual(q.execute('SELECT * FROM usage').fetchone(), (17, 30))
            self.assertEqual(q.execute('SELECT state FROM jobs WHERE host="excluded.edu"').fetchone()[0], 'done')
        self.assertGreater(self.d.execute('SELECT next_due FROM refresh_sources WHERE url LIKE "%held.edu%"').fetchone()[0], time.time())

    def test_agent_uses_subscription_read_only_job_and_validates_result(self):
        row = self.capture()
        s.issue(self.d, row, 'missing_adapter', HTML)
        seen = {}
        decision = self.decision(row)

        class Process:
            returncode = 0
            pid = 999999

            def __init__(self, argv, **kwargs):
                seen.update(argv=argv, **kwargs)
                Path(argv[argv.index('--output-last-message') + 1]).write_text(json.dumps(decision))

            def communicate(self, prompt, timeout):
                seen['prompt'] = prompt

        with patch.object(s.subprocess, 'Popen', Process), patch.dict('os.environ', {'OPENAI_API_KEY': 'not-for-this-job'}):
            self.assertTrue(s.run_agent(self.d, self.root))
        self.assertIn('--ignore-user-config', seen['argv'])
        self.assertIn('skills.include_instructions=false', seen['argv'])
        self.assertIn('skills.max_context_tokens=1', seen['argv'])
        self.assertTrue(any(arg.startswith('model_instructions_file=') for arg in seen['argv']))
        self.assertIn('secret_auth_storage', seen['argv'])
        self.assertIn('shell_tool', seen['argv'])
        self.assertEqual(seen['argv'][seen['argv'].index('--sandbox') + 1], 'read-only')
        self.assertNotIn('OPENAI_API_KEY', seen['env'])
        self.assertEqual(self.d.execute('SELECT state FROM issues').fetchone()[0], 'resolved')

    def test_quota_stops_model_calls_without_consuming_source_job_attempts(self):
        row = self.capture()
        s.issue(self.d, row, 'missing_adapter', HTML)

        class Process:
            returncode = 1
            pid = 999999

            def __init__(self, argv, **kwargs):
                kwargs['stdout'].write('Usage limit reached')

            def communicate(self, prompt, timeout):
                pass

        with patch.object(s.subprocess, 'Popen', Process):
            self.assertFalse(s.run_agent(self.d, self.root))
        self.assertEqual(self.d.execute('SELECT state,attempts FROM issues').fetchone()[:], ('ready', 0))
        with patch.object(s.subprocess, 'Popen') as process:
            self.assertFalse(s.run_agent(self.d, self.root))
            process.assert_not_called()

    def test_official_bulk_replay_keeps_year_and_missing_value_codes(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('cost1_2024.csv', 'UNITID,AMOUNT,FLAG,UNKNOWN\n228778,0,-2,\n')
        rows = ipeds_cost(buffer.getvalue(), 'https://nces.ed.gov/ipeds/complete-data-files/COST1_2024.zip')
        self.assertEqual(rows[0]['collection_year'], 2024)
        self.assertEqual(rows[0]['raw_record'], {'UNITID': '228778', 'AMOUNT': '0', 'FLAG': '-2', 'UNKNOWN': ''})
        with self.assertRaises(ValueError):
            ipeds_cost(buffer.getvalue(), 'https://untrusted.example/COST1_2024.zip')

    def test_shutdown_escalates_and_reaps_an_unresponsive_agent(self):
        process = unittest.mock.Mock(pid=123)
        process.poll.return_value = None
        process.wait.side_effect = [s.subprocess.TimeoutExpired('agent', 10), -9]
        with patch.object(s, 'AGENT_PROCESS', process), patch.object(s.os, 'killpg') as kill:
            s.terminate_agent()
        self.assertEqual([call.args for call in kill.call_args_list], [(123, s.signal.SIGTERM), (123, s.signal.SIGKILL)])


class RuntimeTests(unittest.TestCase):
    def test_failed_child_terminates_the_other_stage(self):
        import scraper_runtime as runtime
        failed = unittest.mock.Mock(returncode=7)
        failed.poll.return_value = 7
        other = unittest.mock.Mock(returncode=None)
        other.poll.return_value = None
        with patch.object(runtime.subprocess, 'Popen', side_effect=[failed, other]), patch.object(runtime.signal, 'signal'):
            self.assertEqual(runtime.supervise([['one'], ['two']]), 1)
        other.send_signal.assert_called_once_with(s.signal.SIGTERM)
        other.wait.assert_called_once()


if __name__ == '__main__':
    unittest.main()
