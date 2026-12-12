import gzip
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import replay_acc
import scraper_supervisor as s
from scraper_acc import PREFIX, acc_records, acc_url

PLAN = '00000000-aaaa-bbbb-cccc-000000000001'
TERM = '00000000-aaaa-bbbb-cccc-000000000002'
DETAIL = f'{PREFIX}floorplandetails/{PLAN}/{TERM}'
LIST = PREFIX + 'floorplans/012'


def detail():
    return {'FloorplanID': PLAN, 'TermID': TERM, 'TermName': 'Fall & Spring',
            'FooterText': 'Rates&nbsp;per installment',
            'Layouts': [{'ID': 'layout1', 'Title': 'Private bedroom', 'Price': 995, 'AdjustedPrice': 0,
                         'PriceMask': 'Call', 'Available': False, 'PricingText': 'Per Installment/Person',
                         'ApplicationDetail': [{'Amount': 150, 'Waived': True}]}]}


def inventory():
    return {'FloorplanListID': '012', 'Terms': [{'ID': TERM, 'Text': 'Fall & Spring', 'Attributes': [
        {'FloorplanID': PLAN, 'DetailUrl': DETAIL.removeprefix('https://www.americancampus.com'),
         'Price': 'Call', 'IsRatesApproved': False}]}]}


def encode(value):
    return json.dumps(value).encode()


class SourceTests(unittest.TestCase):
    def test_exact_endpoints(self):
        for url in [DETAIL, LIST]:
            self.assertTrue(acc_url(url))
            for wrong in [url.replace('https:', 'http:'), url + '?q=1', url + '#test',
                          url.replace('.com/', '.com.example/'), url + '/', url[:-6]]:
                self.assertFalse(acc_url(wrong))

    def test_preserve_raw_layout_and_terms_without_conversion(self):
        data = detail()
        item, = acc_records(encode(data), DETAIL)
        self.assertEqual(item['source_pointer'], '/Layouts/0')
        self.assertEqual(item['raw_record'], data['Layouts'][0])
        self.assertEqual(item['term_name'], data['TermName'])
        self.assertEqual(item['footer'], data['FooterText'])
        self.assertNotIn('monthly', json.dumps(item))

    def test_inventory_is_not_a_layout(self):
        data = inventory()
        item, = acc_records(encode(data), LIST)
        self.assertEqual(item['record_type'], 'acc_inventory')
        self.assertEqual(item['source_pointer'], '/Terms/0/Attributes/0')
        self.assertEqual(item['raw_record'], data['Terms'][0]['Attributes'][0])
        data['Terms'][0]['ID'] = PLAN
        with self.assertRaises(ValueError):
            acc_records(encode(data), LIST)

    def test_schema_drift_fails_the_entire_source(self):
        for bad in [{'TermID': PLAN}, {'FloorplanID': TERM}, {'Layouts': []},
                    {'Layouts': detail()['Layouts'] * 2}, {'Layouts': [None]}]:
            with self.assertRaises(ValueError):
                acc_records(encode(detail() | bad), DETAIL)
        for bad in [{'Price': True}, {'AdjustedPrice': float('nan')}, {'PricingText': ''},
                    {'ApplicationDetail': {}}, {'Available': 1}]:
            data = detail()
            data['Layouts'][0].update(bad)
            with self.assertRaises(ValueError):
                acc_records(encode(data), DETAIL)
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            acc_records(b'{"TermID":"wrong",' + encode(detail())[1:], DETAIL)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        patcher = patch.object(s, 'PROJECT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.raw = encode(detail())
        sha = s.digest(self.raw)
        self.path = self.root / 'captures' / s.digest(DETAIL) / '1' / 'raw' / (sha + '.gz')
        self.d = s.connect(self.root)
        self.addCleanup(self.d.close)
        self.q = sqlite3.connect(self.root / 'queue.sqlite')
        self.addCleanup(self.q.close)
        self.q.executescript('''CREATE TABLE documents(id INTEGER PRIMARY KEY,url,sha,complete,captured_at,archive_at,raw_path);
            CREATE VIRTUAL TABLE search USING fts5(doc_id UNINDEXED,title,body);''')
        args = (DETAIL, sha, '2026-11-30T22:15:00Z', str(self.path))
        with self.q, self.d:
            self.q.execute('INSERT INTO documents VALUES(1,?,?,1,?,NULL,?)', args)
            self.q.execute('INSERT INTO search VALUES(1,?,?)', (DETAIL, self.raw.decode().replace('&nbsp;', '\xa0')))
            self.d.execute("""INSERT INTO captures(id,url,sha,complete,captured_at,raw_path,state,category,issue_id)
                VALUES(1,?,?,1,?,?,'needs_adapter','offers','case')""", args)
            self.d.execute("INSERT INTO issues(id,state,kind) VALUES('case','engineering','missing_adapter')")
        self.row = self.d.execute('SELECT * FROM captures').fetchone()

    def test_preview_and_idempotent_load_leave_acquisition_alone(self):
        self.assertEqual(replay_acc.replay(self.root)['counts']['verified'], 1)
        self.assertFalse(self.path.exists())
        self.assertEqual(replay_acc.replay(self.root, True)['counts']['acc_layout'], 1)
        self.assertEqual(gzip.decompress(self.path.read_bytes()), self.raw)
        self.assertEqual(replay_acc.replay(self.root, True)['counts'], {})
        obs, = self.d.execute('SELECT * FROM source_records')
        self.assertEqual(obs['source_sha256'], s.digest(self.raw))
        self.assertEqual(obs['captured_at'], self.row['captured_at'])
        self.assertEqual(self.d.execute('SELECT count(*) FROM refresh_sources').fetchone()[0], 0)

    def test_shifted_row_and_ambiguous_link(self):
        with self.q:
            self.q.execute("UPDATE search SET rowid=42 WHERE doc_id=1")
        self.assertEqual(replay_acc.replay(self.root)['counts']['verified'], 1)
        with self.q:
            self.q.execute("INSERT INTO search VALUES(1,?,?)", (DETAIL, self.raw.decode()))
        self.assertEqual(replay_acc.replay(self.root, True)['failed'], 1)
        self.assertFalse(self.path.exists())

    def test_reject_unverified_or_wrong_document(self):
        for sql in ["UPDATE search SET body='{}'", 'UPDATE search SET doc_id=7',
                    'UPDATE documents SET complete=0', "UPDATE documents SET url='x'"]:
            with self.q:
                self.q.execute(sql)
            self.assertEqual(replay_acc.replay(self.root, True)['failed'], 1)
            self.assertFalse(self.path.exists())
            with self.q:
                self.q.execute('UPDATE search SET doc_id=1,body=?', (self.raw.decode(),))
                self.q.execute('UPDATE documents SET complete=1,url=?', (DETAIL,))

    def test_skip_incomplete_capture_and_unrelated_group(self):
        for sql in ['UPDATE captures SET complete=0', "UPDATE issues SET state='deferred'"]:
            with self.d:
                self.d.execute(sql)
            self.assertEqual(replay_acc.replay(self.root, True)['counts'], {})
            with self.d:
                self.d.execute('UPDATE captures SET complete=1')
        self.assertFalse(self.path.exists())

    def test_no_overwrite_or_path_escape(self):
        with self.assertRaises(ValueError):
            replay_acc.restore(self.root, dict(self.row) | {'raw_path': str(self.root / 'other.gz')}, self.raw)
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b'original')
        self.assertEqual(replay_acc.replay(self.root, True)['failed'], 1)
        self.assertEqual(self.path.read_bytes(), b'original')

    def test_normal_pipeline_and_archive_clocks(self):
        with self.d:
            self.d.execute('''INSERT INTO captures(id,url,sha,captured_at,archive_at,raw_path,complete,category,state)
                SELECT 2,?,sha,captured_at,'2025-01-01',raw_path,complete,category,'ready' FROM captures''',
                ('https://web.archive.org/web/20250101000000id_/' + DETAIL,))
        archived = self.d.execute('SELECT * FROM captures WHERE id=2').fetchone()
        s.extraction(self.d, archived, self.raw)
        self.assertEqual(self.d.execute('SELECT archive_at FROM source_records').fetchone()[0], '2025-01-01')
        self.assertEqual(self.d.execute('SELECT count(*) FROM refresh_sources').fetchone()[0], 0)
        s.extraction(self.d, self.row, self.raw)
        self.assertEqual(self.d.execute('SELECT hours FROM refresh_sources').fetchone()[0], 24)
        self.assertEqual(self.d.execute('SELECT adapter FROM source_records').fetchone()[0], 'acc-floorplans')
