import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from scraper_feed_sources import claude_events, discover_claude


class ClaudeAdapterTests(unittest.TestCase):
    def registration(self, home, pid, session, **overrides):
        cwd = '/Users/example/Projects/worker'
        metadata = {'pid': pid, 'sessionId': session, 'cwd': cwd, 'name': 'Source review', 'status': 'idle', 'updatedAt': 1_000_000_000_000, 'statusUpdatedAt': 1_000_000_000_000, 'procStart': 'Mon Nov 30 15:12:13 2026'}
        metadata.update(overrides)
        folder = home / '.claude/sessions'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{pid}.json').write_text(json.dumps(metadata))
        slug = re.sub(r'[^a-zA-Z0-9-]', '-', cwd)
        transcript = home / '.claude/projects' / slug / (session + '.jsonl')
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text('')
        return transcript

    def test_live_idle_registration_is_not_excluded_by_age(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            self.registration(home, 12, 'session-abc')
            with patch('scraper_feed_sources._processes', return_value={12: {'started': 'Mon Nov 30 15:12:13 2026', 'command': '/runtime/claude'}}):
                rows = discover_claude(home, 2_000_000_000)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['id'], 'claude:session-abc')
            self.assertEqual(rows[0]['status'], 'idle')
            self.assertEqual(rows[0]['updated_at'], 1_000_000_000)
            self.assertNotIn('parent_id', rows[0])

    def test_dead_reused_pid_and_missing_transcript_are_excluded(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            self.registration(home, 12, 'dead')
            self.registration(home, 13, 'reused')
            transcript = self.registration(home, 14, 'missing')
            transcript.unlink()
            processes = {13: {'started': 'Tue Dec 1 10:00:00 2026', 'command': '/runtime/claude'}, 14: {'started': 'Mon Nov 30 15:12:13 2026', 'command': '/runtime/claude'}}
            with patch('scraper_feed_sources._processes', return_value=processes):
                self.assertEqual(discover_claude(home, 2_000_000_000), [])

    def test_only_public_text_and_generic_activity_are_returned(self):
        record = {'type': 'assistant', 'timestamp': '2026-11-30T16:30:00Z', 'message': {'role': 'assistant', 'content': [{'type': 'thinking', 'thinking': 'private reasoning'}, {'type': 'text', 'text': 'Verified two source rows.'}, {'type': 'tool_use', 'name': 'Bash', 'input': {'command': 'password=secret'}}], 'stop_reason': 'tool_use'}}
        events = claude_events(record)
        self.assertEqual([e['kind'] for e in events], ['update', 'activity'])
        self.assertEqual(events[0]['text'], 'Verified two source rows.')
        self.assertEqual(events[1]['text'], 'Working in the terminal')
        self.assertNotIn('private', str(events))
        self.assertNotIn('secret', str(events))

    def test_user_tool_outputs_and_request_blobs_are_ignored(self):
        for kind in ('user', 'api-request', 'api-request-blob', 'system', 'queue-operation'):
            self.assertEqual(claude_events({'type': kind, 'message': {'content': [{'type': 'text', 'text': 'hidden'}]}}), [])

    def test_turn_end_and_browser_markup(self):
        record = {'type': 'assistant', 'timestamp': '2026-11-30T16:30:00Z', 'message': {'content': [{'type': 'text', 'text': 'Shipped.\n::browser-complete{title="Finished review"}'}], 'stop_reason': 'end_turn'}}
        events = claude_events(record)
        self.assertEqual(events[0]['text'], 'Shipped.')
        self.assertTrue(events[0]['finished'])
        record['message']['content'] = [{'type': 'text', 'text': '::browser-complete{title="Finished review"}'}]
        self.assertEqual(claude_events(record)[0]['kind'], 'state')

    def test_malformed_rows_do_not_break_stream(self):
        for record in (None, [], {}, {'type': 'assistant', 'message': None}, {'type': 'assistant', 'timestamp': None, 'message': {'content': []}}):
            self.assertEqual(claude_events(record), [])


if __name__ == '__main__':
    unittest.main()
