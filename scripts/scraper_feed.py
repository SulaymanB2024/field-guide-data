#!/usr/bin/env python3
"""A read-only, dependency-free activity desk for local collection teams."""
from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import select
import shutil
import sqlite3
import sys
import termios
import textwrap
import time
import tty

HOME = Path.home()
DEFAULT_CONFIG = HOME / '.config/scraper-feed/config.json'
ESC = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))')


def clean(value):
    """Never allow a log message to execute terminal controls."""
    value = ESC.sub('', str(value))
    value = ''.join(c for c in value if c.isprintable() or c in '\n\t')
    value = re.sub(r'(?i)\b(bearer\s+)[\w.\-]+', r'\1[redacted]', value)
    value = re.sub(r'(?i)((?:api[_-]?key|token|password|secret)\s*[=:]\s*)[^\s,;]+', r'\1[redacted]', value)
    value = re.sub(r'https?://\S+', lambda m: m[0].split('?')[0], value)
    value = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', value)
    return ' '.join(value.replace('`', '').replace('**', '').split())


def stamp(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError, AttributeError):
        return 0


def age(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f'{seconds}s'
    if seconds < 3600:
        return f'{seconds // 60}m'
    return f'{seconds // 3600}h'


def load_json(path):
    try:
        return json.loads(Path(path).expanduser().read_text())
    except (OSError, ValueError):
        return {}


class Tail:
    """Read a bounded initial history, then only appended bytes; keep partial lines."""
    def __init__(self, path):
        self.path = Path(path)
        self.offset = 0
        self.pending = b''
        self.identity = None

    def read(self):
        try:
            stat = self.path.stat()
            identity = (stat.st_dev, stat.st_ino)
            first = self.identity != identity or stat.st_size < self.offset
            if first:
                self.offset = max(0, stat.st_size - 4_000_000)
                self.pending = b''
                self.identity = identity
            with self.path.open('rb') as source:
                source.seek(self.offset)
                chunk = source.read(4_000_000)
                self.offset = source.tell()
            if first and self.offset - len(chunk) > 0:
                chunk = chunk.partition(b'\n')[2]
            lines = (self.pending + chunk).split(b'\n')
            self.pending = lines.pop()
            result = []
            for line in lines:
                try:
                    result.append(json.loads(line))
                except (ValueError, UnicodeDecodeError):
                    pass
            return result
        except OSError:
            return []


class Worker:
    def __init__(self, row, label):
        self.id = row['id']
        self.name = label
        self.lane = clean((row['agent_path'] or '').rsplit('/', 1)[-1].replace('_', ' '))
        self.tail = Tail(row['rollout_path'])
        self.last = 0
        self.last_update = 0
        self.update = 'Waiting for a written progress update.'
        self.tool = ''
        self.finished = False
        self.events = deque(maxlen=8)

    def poll(self):
        for item in self.tail.read():
            at = stamp(item.get('timestamp'))
            payload = item.get('payload', {})
            kind = payload.get('type')
            if item.get('type') == 'event_msg':
                if kind == 'task_started':
                    self.finished = False
                    self.last = max(at, self.last)
                elif kind in ('task_complete', 'turn_aborted'):
                    self.finished = True
                    self.last = max(at, self.last)
                continue
            if item.get('type') != 'response_item':
                continue
            # Deliberately exclude reasoning, tool output and private agent messages.
            if kind == 'message' and payload.get('role') == 'assistant':
                phase = payload.get('phase') or payload.get('channel')
                if phase not in ('commentary', 'final'):
                    continue
                message = clean(' '.join(c.get('text', '') for c in payload.get('content', []) if c.get('type') in ('output_text', 'text')))
                if message:
                    self.update, self.last_update = message, at
                    self.last = max(self.last, at)
                    self.events.append((at, self.name, message))
                    self.finished = phase == 'final'
            elif kind in ('function_call', 'custom_tool_call'):
                self.last = max(self.last, at)
                name = payload.get('name', '').lower()
                labels = [('wait', 'Waiting on a worker or running job'), ('send_message', 'Coordinating with another worker'), ('spawn', 'Assigning a collection task'), ('web', 'Checking a source'), ('exec', 'Working in the terminal'), ('patch', 'Updating collection code'), ('browser', 'Inspecting a source in the browser')]
                self.tool = next((v for k, v in labels if k in name), 'Using a tool')

    def state(self, now):
        if self.finished:
            return 'IDLE'
        if not self.last:
            return 'UNKNOWN'
        return 'RECENT' if now - self.last < 180 else 'QUIET'


class Desk:
    def __init__(self, config, state_dir):
        self.config = config
        self.state_dir = Path(state_dir).expanduser()
        self.workers = {}
        self.warning = ''
        self.discovered = 0
        self.run = {}
        self.cloud = {}
        self.notes = deque(maxlen=30)
        self.previous = None
        self.visible_workers = []

    def ordered_workers(self):
        priority = {label: index for index, label in enumerate(self.config.get('roots', {}).values())}
        return sorted(self.workers.values(), key=lambda w: (w.finished, priority.get(w.name, 100), w.name.casefold()))

    def discover(self):
        databases = sorted(self.state_dir.glob('state_*.sqlite'), key=lambda p: p.stat().st_mtime, reverse=True)
        if not databases:
            self.warning = 'Session index unavailable; collector metrics still refresh.'
            return
        try:
            with sqlite3.connect(f'{databases[0].as_uri()}?mode=ro', uri=True, timeout=.2) as db:
                db.row_factory = sqlite3.Row
                rows = list(db.execute('SELECT id, title, agent_nickname, agent_path, rollout_path, updated_at FROM threads WHERE archived=0'))
                edges = list(db.execute('SELECT parent_thread_id, child_thread_id FROM thread_spawn_edges'))
            roots = self.config.get('roots', {})
            matched = {r['id']: label for prefix, label in roots.items() for r in rows if r['id'].startswith(prefix)}
            if not roots:
                # Discover only collection roots, then follow their actual child edges.
                for row in rows:
                    if not row['agent_path'] and time.time() - row['updated_at'] < 86400 and re.search(r'overnight.*(?:collect|gather)|data audit and expansion', row['title'], re.I):
                        matched[row['id']] = 'Collection lead'
            chosen = set(matched)
            while True:
                expanded = chosen | {r['child_thread_id'] for r in edges if r['parent_thread_id'] in chosen}
                if expanded == chosen:
                    break
                chosen = expanded
            now = time.time()
            for row in rows:
                if row['id'] not in chosen:
                    continue
                if row['id'] not in matched and now - row['updated_at'] > 1800 and row['id'] not in self.workers:
                    continue
                if row['id'] not in self.workers:
                    lane = (row['agent_path'] or '').rsplit('/', 1)[-1].replace('_', ' ')
                    alias = self.config.get('labels', {}).get((row['agent_path'] or '').rsplit('/', 1)[-1])
                    label = matched.get(row['id']) or alias or lane.title() or row['agent_nickname'] or 'Worker'
                    self.workers[row['id']] = Worker(row, clean(label))
            self.warning = '' if chosen else 'No collection sessions found. Set roots in the configuration.'
        except (sqlite3.Error, OSError) as error:
            self.warning = f'Session index temporarily unavailable ({type(error).__name__}); retaining last view.'

    def poll(self):
        now = time.time()
        if now - self.discovered > 15:
            self.discover()
            self.discovered = now
        for worker in self.workers.values():
            worker.poll()
        run = load_json(self.config.get('run_file', ''))
        cloud = load_json(self.config.get('cloud_file', ''))
        if run:
            self.run = run
        if cloud:
            self.cloud = cloud
        current = (cloud.get('captures'), cloud.get('manual_ticks'))
        if self.previous is not None and current != self.previous and current[0] is not None:
            self.notes.append((now, 'Collector', f'{current[0]:,} captures saved across {current[1]:,} collection rounds.'))
        self.previous = current

    def metrics(self):
        baseline = self.run.get('baseline', {})
        published = self.run.get('published_1530', {})
        # Later explicitly published checkpoints supersede earlier ones.
        for key, value in self.run.items():
            if key.startswith('published_') and isinstance(value, dict) and ('priced_properties' in value or 'priced' in value):
                published = value
        pending = self.run.get('pending_1613_cumulative', {})
        working = self.run.get('working_progress', {})
        for key, value in self.run.items():
            if key.startswith('pending_') and isinstance(value, dict) and ('priced' in value or 'priced_properties' in value):
                pending = value
        total = baseline.get('registry')
        priced = published.get('priced_properties', published.get('priced'))
        candidate = pending.get('priced', pending.get('priced_properties', working.get('priced_properties')))
        return total, priced, candidate, baseline.get('numeric_rent')

    def events(self):
        rows = list(self.notes)
        for worker in self.workers.values():
            rows.extend(worker.events)
        return sorted(rows, key=lambda e: e[0], reverse=True)


def render(desk, width=110, height=40, page=0, paused=False, color=False, history=0, detail=None):
    width = max(20, width)
    body = width - 4
    now = time.time()
    lines = []
    def add(text='', tone=''):
        text = clean(text)
        text = text[:body] if len(text) > body else text
        palette = {'accent': '38;5;116', 'muted': '38;5;245', 'good': '38;5;151', 'warn': '38;5;221', 'title': '1;38;5;255'}
        if color and tone in palette:
            text = f'\x1b[{palette[tone]}m{text}\x1b[0m'
        lines.append('  ' + text)
    def wrap(text, limit=2, tone=''):
        parts = textwrap.wrap(clean(text), body, break_long_words=True) or ['']
        for index, part in enumerate(parts[:limit]):
            if index == limit - 1 and len(parts) > limit:
                part = part[:max(0, body - 1)] + '…'
            add(part, tone)
    add('FIELD GUIDE / COLLECTION DESK', 'accent')
    add(datetime.now().astimezone().strftime('%a %b %d · %I:%M:%S %p %Z') + ('   PAUSED' if paused else '   LIVE · refresh 2s'), 'muted')
    add('─' * body, 'muted')
    total, published, candidate, baseline = desk.metrics()
    if total and published is not None:
        filled = min(20, int(20 * published / total))
        wrap(f'PUBLISHED DATA  {published:,} / {total:,} properties priced · {published / total:.1%}', 2, 'title')
        bar = '━' * filled + '·' * (20 - filled)
        gain = f'+{published - baseline:,} since this run began' if baseline is not None else ''
        if width < 65:
            add(bar, 'good')
            add(gain, 'good')
        else:
            add(bar + '   ' + gain, 'good')
        if candidate is not None and candidate > published:
            wrap(f'Pending publication: {candidate:,} priced properties (+{candidate-published:,}). Published count above is the confirmed checkpoint.', 2, 'warn')
    else:
        add('Coverage counts awaiting a collection checkpoint.', 'muted')
    cloud = desk.cloud
    if cloud:
        fresh = stamp(cloud.get('updated_at'))
        state = clean(cloud.get('status', 'unknown')).upper()
        if fresh and now - fresh > 180:
            state = 'STALE'
        pid = cloud.get('runner_pid')
        if pid and state == 'RUNNING':
            try:
                os.kill(int(pid), 0)
            except ProcessLookupError:
                state = 'STOPPED'
            except (PermissionError, ValueError):
                state = 'UNKNOWN'
        captures, rounds = cloud.get('captures', '?'), cloud.get('manual_ticks', '?')
        wrap(f'Cloud collector · {state} · {captures} captures · {rounds} rounds · updated {age(now-fresh) if fresh else "?"} ago', 2, 'good' if state == 'RUNNING' else 'warn')
        failures = cloud.get('consecutive_transport_failures', 0)
        if failures:
            add(f'Transport: {failures} consecutive failures', 'warn')
    if desk.warning:
        wrap(desk.warning, 2, 'warn')
    add()
    workers = desk.ordered_workers()
    slots = max(1, min(7, (height - len(lines) - 9) // 4))
    pages = max(1, math.ceil(len(workers) / slots))
    page %= pages
    desk.visible_workers = workers[page*slots:(page+1)*slots]
    if detail is not None and detail in desk.workers:
        worker = desk.workers[detail]
        add(worker.name.upper(), 'accent')
        add(f'{worker.state(now)} · last activity {age(now-worker.last)} ago', 'muted')
        add()
        add('CURRENT FOCUS', 'accent')
        wrap(worker.update, max(2, (height-len(lines)-5)//2))
        add()
        add('PREVIOUS UPDATES', 'accent')
        for at, name, message in list(worker.events)[:-1][::-1][history:]:
            remaining = height-len(lines)-2
            if remaining < 2:
                break
            add(datetime.fromtimestamp(at).strftime('%H:%M'), 'muted')
            wrap(message, min(5, remaining-1))
        while len(lines) < height-1:
            add()
        add('Esc back · ↑/↓ history · p pause · q quit', 'muted')
        return '\n'.join(lines[:height]), pages
    add(f'WHO IS DOING WHAT   {len(workers)} workers · page {page+1}/{pages}', 'accent')
    for number, worker in enumerate(desk.visible_workers, 1):
        state = worker.state(now)
        add(f'{number}  {worker.name}  ·  {state}  ·  {age(now-worker.last) if worker.last else "?"} ago', 'title' if state == 'RECENT' else 'muted')
        wrap(worker.update, 2)
        if width >= 65:
            update_age = age(now-worker.last_update) if worker.last_update else '?'
            add(f'Last written update {update_age} ago · {worker.tool or "No recent tool activity"}', 'muted')
    if not workers:
        add('Waiting for collection sessions.', 'muted')
    add()
    add('LATEST UPDATES' + (f' · history +{history}' if history else ''), 'accent')
    available = max(0, height - len(lines) - 2)
    for at, name, message in desk.events()[history:]:
        if available < 2:
            break
        clock = datetime.fromtimestamp(at).strftime('%H:%M')
        add(f'{clock}  {name}', 'muted')
        before = len(lines)
        wrap(message, min(2, available-1))
        available -= len(lines) - before + 1
    if not desk.events() and available:
        add('Progress updates appear here as workers report them.', 'muted')
    while len(lines) < height-1:
        add()
    add('1–7 details · n/b pages · p pause · q quit' if width < 65 else '1–7 details · n/b workers · ↑/↓ history · p pause · q quit', 'muted')
    return '\n'.join(lines[:height]), pages


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--state-dir', default=str(HOME / '.codex'))
    parser.add_argument('--once', action='store_true', help='Print a single plain-text view')
    parser.add_argument('--stream', action='store_true', help='Append only new progress updates')
    parser.add_argument('--width', type=int)
    parser.add_argument('--height', type=int)
    args = parser.parse_args(argv)
    config = load_json(args.config)
    desk = Desk(config, args.state_dir)
    desk.poll()
    if args.once or (not (sys.stdout.isatty() and sys.stdin.isatty()) and not args.stream):
        size = shutil.get_terminal_size((110, 42))
        print(render(desk, args.width or size.columns, args.height or max(size.lines, 42))[0])
        return 0
    if args.stream:
        seen = set()
        try:
            while True:
                desk.poll()
                for at, name, message in reversed(desk.events()):
                    key = (at, name, message)
                    if key not in seen:
                        print(f'{datetime.fromtimestamp(at):%H:%M:%S}  {name}  {message}', flush=True)
                        seen.add(key)
                time.sleep(2)
        except KeyboardInterrupt:
            return 0
    previous = termios.tcgetattr(sys.stdin)
    page, paused, history, detail = 0, False, 0, None
    try:
        tty.setcbreak(sys.stdin.fileno())
        sys.stdout.write('\x1b[?1049h\x1b[?25l')
        while True:
            if not paused:
                desk.poll()
            size = shutil.get_terminal_size((110, 40))
            view, pages = render(desk, args.width or size.columns, args.height or size.lines, page, paused, 'NO_COLOR' not in os.environ, history, detail)
            sys.stdout.write('\x1b[H' + view.replace('\n', '\x1b[K\r\n') + '\x1b[K')
            sys.stdout.flush()
            if select.select([sys.stdin], [], [], 2)[0]:
                key = os.read(sys.stdin.fileno(), 32)
                if b'q' in key:
                    break
                if key == b'p':
                    paused = not paused
                if key == b'n':
                    page = (page + 1) % pages
                if key == b'b':
                    page = (page - 1) % pages
                if key == b'r':
                    desk.discovered = 0
                    history = 0
                if key == b'\x1b':
                    detail = None
                    history = 0
                if key in (b'1', b'2', b'3', b'4', b'5', b'6', b'7'):
                    index = int(key)-1
                    if index < len(desk.visible_workers):
                        detail = desk.visible_workers[index].id
                        history = 0
                if key == b'\x1b[A':
                    history = min(max(0, len(desk.events())-1), history+1)
                if key == b'\x1b[B':
                    history = max(0, history-1)
    except KeyboardInterrupt:
        pass
    finally:
        termios.tcsetattr(sys.stdin, termios.TCSADRAIN, previous)
        sys.stdout.write('\x1b[?25h\x1b[?1049l')
        sys.stdout.flush()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
