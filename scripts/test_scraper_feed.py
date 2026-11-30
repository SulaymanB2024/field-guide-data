import json
from pathlib import Path
import tempfile
import time
import unittest

from scraper_feed import Desk, Tail, Worker, clean, render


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
        desk = Desk({}, '/nonexistent')
        desk.run = {'baseline': {'registry': 100, 'numeric_rent': 20}, 'published_1530': {'priced_properties': 30}, 'pending_1630': {'priced': 45}}
        self.assertEqual(desk.metrics(), (100, 30, 45, 20))
        for width in (28, 48, 110, 160):
            view, _ = render(desk, width, 42)
            self.assertEqual(len(view.splitlines()), 42)
            self.assertTrue(all(len(line) <= width for line in view.splitlines()))
        view, _ = render(desk, 110, 42)
        self.assertIn('30 / 100', view)
        self.assertIn('Pending publication: 45', view)

    def test_missing_index_is_visible(self):
        desk = Desk({}, '/nonexistent')
        desk.poll()
        self.assertIn('unavailable', desk.warning)

    def test_numbered_details_match_page_and_order_does_not_jump(self):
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
            render(desk, 110, 44, page=1)
            visible = [w.id for w in desk.visible_workers]
            self.assertEqual(visible, ['7', '8', '9'])
            view, _ = render(desk, 110, 44, page=1, detail=visible[0])
            self.assertIn('Full update for worker 7', view)


if __name__ == '__main__':
    unittest.main()
