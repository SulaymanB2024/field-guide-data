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
import subprocess
import signal
from dataclasses import dataclass
import unicodedata
from contextlib import closing

HOME = Path.home()
DEFAULT_CONFIG = HOME / '.config/scraper-feed/config.json'
ESC = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))')
GROUPS = ('All', 'Collection', 'Search', 'Sites', 'Other')


def columns(text):
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1 for c in text)


def fit(text, width, ellipsis=False):
    text = ''.join(c for c in ESC.sub('', str(text)) if c.isprintable())
    if columns(text) <= width:
        return text
    limit = max(0, width - int(ellipsis))
    result = ''
    for char in text:
        if columns(result + char) > limit:
            break
        result += char
    return result + ('…' if ellipsis and width else '')


def topic(text):
    value = text.lower()
    if re.search(r'\bsearch\b|seo|semrush|backlink|indexing', value):
        return 'Search'
    if re.search(r'collect|scrap|rent|price|source|extract|data|warehouse|normaliz|academic|coverage', value):
        return 'Collection'
    if re.search(r'guide|campus|site|design|housing|deploy|release|page|dev |article|content|display', value):
        return 'Sites'
    return 'Other'


@dataclass(frozen=True)
class Event:
    at: float
    worker: str
    name: str
    text: str
    kind: str = 'update'

    @property
    def key(self):
        return (self.at, self.worker, self.text)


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
        row = dict(row)
        self.id = row['id']
        self.name = label
        self.lane = clean((row['agent_path'] or '').rsplit('/', 1)[-1].replace('_', ' '))
        self.tail = Tail(row['rollout_path'])
        self.last = 0
        self.last_update = 0
        self.update = 'Waiting for a written progress update.'
        self.tool = ''
        self.finished = False
        self.events = deque(maxlen=40)
        self.source = row.get('source', 'Codex')
        self.parent = row.get('parent_id')
        self.group = row.get('group') or topic(self.lane + ' ' + label)
        self.nickname = row.get('agent_nickname') or ''
        self.metadata_at = row.get('updated_at', 0)
        self.observed_status = row.get('status', '')
        self.status_at = row.get('status_at', 0)

    def record(self, text, at, kind='update'):
        text = clean(text)
        if not text or text.startswith('::browser-complete'):
            return
        event = Event(at, self.id, self.name, text, kind)
        if not self.events or event.key != self.events[-1].key:
            self.events.append(event)
        self.update, self.last_update = text, at
        self.last = max(self.last, at)

    def poll(self):
        if self.source == 'Collector':
            return
        for item in self.tail.read():
            if self.source == 'Claude':
                from scraper_feed_sources import claude_events
                for event in claude_events(item):
                    at = event['at']
                    if event['kind'] == 'update':
                        self.record(event['text'], at, 'done' if event.get('finished') else 'update')
                    elif event['kind'] == 'activity':
                        self.tool = event['text']
                    self.last = max(self.last, at)
                    if 'finished' in event:
                        self.finished = event['finished']
                continue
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
                if message and not message.startswith('::browser-complete'):
                    self.record(message, at, 'done' if phase == 'final' else 'update')
                    self.finished = phase == 'final'
            elif kind in ('function_call', 'custom_tool_call'):
                self.last = max(self.last, at)
                self.finished = False
                name = payload.get('name', '').lower()
                labels = [('wait', 'Waiting on a worker or running job'), ('send_message', 'Coordinating with another worker'), ('spawn', 'Assigning a collection task'), ('web', 'Checking a source'), ('exec', 'Working in the terminal'), ('patch', 'Updating collection code'), ('browser', 'Inspecting a source in the browser')]
                self.tool = next((v for k, v in labels if k in name), 'Using a tool')

    def state(self, now):
        if self.source == 'Collector' and self.observed_status in ('stopped','complete','completed','idle'):
            return 'IDLE'
        if self.source == 'Collector' and self.observed_status not in ('running','active'):
            return 'UNKNOWN'
        if self.source == 'Claude' and self.observed_status == 'idle' and self.status_at >= self.last:
            return 'IDLE'
        if self.finished:
            return 'IDLE'
        if not self.last:
            return 'UNKNOWN'
        return 'RECENT' if now - self.last < 180 else 'QUIET'


class Desk:
    def __init__(self, config, state_dir):
        self.config = config
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.workers = {}
        self.warning = ''
        self.discovered = 0
        self.run = {}
        self.cloud = {}
        self.notes = deque(maxlen=30)
        self.previous = None
        self.visible_workers = []
        self.source_counts = {}
        self.source_warnings = []
        self.control_reader = None
        self.control = {}
        self.control_at = 0
        self.control_job = None
        self.control_message = ''
        self.control_job_started = 0

    def ordered_workers(self):
        priority = {label: index for index, label in enumerate(self.config.get('roots', {}).values())}
        return sorted(self.workers.values(), key=lambda w: (w.finished, priority.get(w.name, 100), w.name.casefold()))

    def filtered_workers(self, group='All'):
        return [w for w in self.ordered_workers() if group == 'All' or w.group == group]

    def discover(self):
        databases = sorted(self.state_dir.glob('state_*.sqlite'), key=lambda p: p.stat().st_mtime, reverse=True)
        if not databases:
            self.warning = 'Session index unavailable; collector metrics still refresh.'
            return
        try:
            with closing(sqlite3.connect(f'{databases[0].as_uri()}?mode=ro', uri=True, timeout=.2)) as db:
                db.row_factory = sqlite3.Row
                names = {r['name'] for r in db.execute('PRAGMA table_info(threads)')}
                display_name = 'name' if 'name' in names else "'' AS name"
                rows = [dict(r) for r in db.execute(f'SELECT id, title, {display_name}, agent_nickname, agent_path, rollout_path, updated_at FROM threads WHERE archived=0')]
                edges = list(db.execute('SELECT parent_thread_id, child_thread_id FROM thread_spawn_edges'))
            roots = self.config.get('roots', {})
            matched = {r['id']: label for prefix, label in roots.items() for r in rows if r['id'].startswith(prefix)}
            if not roots:
                # Discover only collection roots, then follow their actual child edges.
                for row in rows:
                    if not row['agent_path'] and time.time() - row['updated_at'] < 86400 and re.search(r'overnight.*(?:collect|gather)|data audit and expansion', row['title'], re.I):
                        matched[row['id']] = 'Collection lead'
            all_scope = self.config.get('scope','all') == 'all'
            chosen = set() if all_scope else set(matched)
            if all_scope:
                cutoff = time.time()-3600*self.config.get('recent_hours', 4)
                chosen.update(row['id'] for row in rows if row['updated_at'] >= cutoff)
            while True:
                expanded = chosen | {r['child_thread_id'] for r in edges if r['parent_thread_id'] in chosen}
                if expanded == chosen:
                    break
                chosen = expanded
            now = time.time()
            parents = {r['child_thread_id']: r['parent_thread_id'] for r in edges}
            by_id = {r['id']: r for r in rows}
            chosen.update(parents[key] for key in list(chosen) if key in parents and parents[key] in by_id)
            sources = 0
            accepted = set()
            for row in rows:
                if row['id'] not in chosen:
                    continue
                if (all_scope or row['id'] not in matched) and now-row['updated_at']>3600*self.config.get('recent_hours',4):
                    continue
                accepted.add(row['id'])
                sources += 1
                row['parent_id'] = parents.get(row['id'])
                if row['id'] not in self.workers:
                    lane = (row['agent_path'] or '').rsplit('/', 1)[-1].replace('_', ' ')
                    alias = self.config.get('labels', {}).get((row['agent_path'] or '').rsplit('/', 1)[-1])
                    root_name = row.get('name') or re.sub(r'^#+\s*', '', row['title'].split('\n', 1)[0])
                    label = matched.get(row['id']) or alias or lane.title() or fit(root_name, 52, True) or row['agent_nickname'] or 'Worker'
                    self.workers[row['id']] = Worker(row, clean(label))
                self.workers[row['id']].metadata_at = row['updated_at']
                if self.workers[row['id']].tail.path != Path(row['rollout_path']):
                    self.workers[row['id']].tail = Tail(row['rollout_path'])
            self.source_counts['Codex'] = sources
            for key,worker in list(self.workers.items()):
                if worker.source=='Codex' and key not in accepted:
                    del self.workers[key]
            self.warning = '' if chosen else 'No collection sessions found. Set roots in the configuration.'
        except (sqlite3.Error, OSError) as error:
            self.warning = f'Session index temporarily unavailable ({type(error).__name__}); retaining last view.'

    def discover_other_sources(self):
        self.source_warnings = []
        if not self.config.get('include_claude', True):
            return
        try:
            from scraper_feed_sources import discover_claude
            rows = discover_claude(HOME, time.time(), self.config.get('recent_hours', 4))
            ids = set()
            for row in rows:
                ids.add(row['id'])
                if row['id'] not in self.workers:
                    self.workers[row['id']] = Worker(row, clean(row.get('name') or row.get('title') or 'Claude session'))
                worker = self.workers[row['id']]
                worker.observed_status = row.get('status', '')
                worker.status_at = row.get('status_at', 0)
                worker.metadata_at = row.get('updated_at', 0)
            self.source_counts['Claude'] = len(rows)
            for key, worker in list(self.workers.items()):
                if worker.source == 'Claude' and key not in ids:
                    del self.workers[key]
        except (ImportError, OSError, ValueError) as error:
            self.source_warnings.append(f'Claude discovery: {type(error).__name__}')

    def poll(self):
        now = time.time()
        if self.control_job and self.control_job.poll() is None and now-self.control_job_started>35:
            self.close_control_job()
            self.control_message='Cloud status refresh timed out; the previous snapshot is preserved.'
        if self.control_job and self.control_job.poll() is not None:
            stdout,stderr=self.control_job.communicate()
            self.control_message = 'Cloud snapshot refreshed.' if self.control_job.returncode==0 else 'Refresh blocked: '+clean(stderr.strip().splitlines()[-1] if stderr.strip() else 'existing guard refused')
            self.control_job = None
            self.control_at = 0
        if now - self.discovered > 10:
            self.discover()
            self.discover_other_sources()
            self.discovered = now
        for worker in self.workers.values():
            worker.poll()
        run = load_json(self.config.get('run_file', ''))
        cloud = load_json(self.config.get('cloud_file', ''))
        if run:
            self.run = run
        if cloud:
            self.cloud = cloud
        self.poll_collectors()
        current = (cloud.get('captures'), cloud.get('manual_ticks'))
        self.previous = current
        if now-self.control_at >= 5:
            try:
                from scraper_feed_control import ControlReader
                if self.control_reader is None:
                    self.control_reader = ControlReader(self.config,home=HOME)
                self.control = self.control_reader.poll(now=now)
                self.control_at = now
            except ImportError:
                pass
            except (OSError,ValueError) as error:
                self.control = {'panels':[{'id':'status','title':'Control status','state':'unknown','summary':type(error).__name__,'details':[]}]}

    def refresh_cloud_status(self):
        config=self.config.get('control',{})
        if self.control_job:
            self.control_message='A status refresh is already running.'
            return
        bootstrap=config.get('transport_bootstrap')
        origin=config.get('worker_origin')
        output=config.get('budget_file')
        if not bootstrap or not origin or not output:
            self.control_message='Status refresh is not configured by the transport owner.'
            return
        python=config.get('transport_python') or sys.executable
        self.control_job=subprocess.Popen([python,bootstrap,str(Path(__file__).resolve().with_name('scraper_feed_snapshot.py')),'--origin',origin,'--output',output],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
        self.control_job_started=time.time()
        self.control_message='Refreshing one status page through the existing transport guard…'

    def close_control_job(self):
        if not self.control_job:
            return
        if self.control_job.poll() is None:
            os.killpg(self.control_job.pid,signal.SIGTERM)
            try:self.control_job.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(self.control_job.pid,signal.SIGKILL)
                self.control_job.communicate()
        else:
            self.control_job.communicate()
        self.control_job=None

    def poll_collectors(self):
        jobs = []
        if self.cloud:
            cloud = self.cloud
            summary, _ = cloud_summary(self)
            status = 'stopped' if 'stopped' in summary else cloud.get('status','unknown')
            jobs.append(('collector:cloud','Cloud collection window',cloud.get('updated_at'),summary,status))
        transit = load_json(self.config.get('transit_file',''))
        if transit:
            feeds = transit.get('feeds',{})
            outcomes = ' · '.join(f"{name}: {value.get('outcome','unknown')}" for name,value in feeds.items() if isinstance(value,dict))
            fresh = max((stamp(v.get('last_ok_at')) for v in feeds.values() if isinstance(v,dict)),default=0)
            captured_at = datetime.fromtimestamp(fresh).strftime('%H:%M:%S') if fresh else 'unknown'
            summary = f'Transit snapshots · {outcomes}. Latest capture {captured_at}; budget {transit.get("budget_mode","unknown")}.'
            if transit.get('warning'):
                summary += ' '+clean(transit['warning'])
            jobs.append(('collector:transit','CapMetro live transit',transit.get('updated_at'),summary,transit.get('loop_status','unknown')))
        for key,name,updated,summary,status in jobs:
            if key not in self.workers:
                self.workers[key] = Worker({'id':key,'rollout_path':'/nonexistent','agent_path':'','source':'Collector','group':'Collection'},name)
            worker = self.workers[key]
            worker.observed_status = status
            at = stamp(updated)
            if summary != worker.update:
                worker.record(summary,at,'capture')
            worker.last = at
        self.source_counts['Collector'] = len(jobs)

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

    def events(self, group='All', worker_id=None):
        rows = list(self.notes) if not worker_id and group in ('All','Collection') else []
        for worker in self.workers.values():
            if worker_id and worker.id != worker_id:
                continue
            if group != 'All' and worker.group != group:
                continue
            rows.extend(worker.events)
        return sorted({e.key: e for e in rows}.values(), key=lambda e: e.at, reverse=True)


PALETTE = {'accent': '38;5;116', 'muted': '38;5;245', 'good': '38;5;151', 'warn': '38;5;221', 'title': '1;38;5;255', 'label': '38;5;180', 'selected': '1;38;5;255;48;5;237'}
_RUNNER_CACHE = {}


def runner_matches(pid,script):
    try:pid=int(pid)
    except (TypeError,ValueError):return False
    if pid<=0:return False
    key=(pid,script)
    cached=_RUNNER_CACHE.get(key)
    if cached and time.monotonic()-cached[0]<5:return cached[1]
    try:
        result=subprocess.run(['ps','-p',str(pid),'-o','command='],capture_output=True,text=True,timeout=1)
        live=result.returncode==0 and script in result.stdout
    except (OSError,subprocess.SubprocessError):live=False
    _RUNNER_CACHE[key]=(time.monotonic(),live)
    return live


def style(text, tone, color):
    return f'\x1b[{PALETTE[tone]}m{text}\x1b[0m' if color and tone in PALETTE else text


def cloud_summary(desk):
    cloud = desk.cloud
    if not cloud:
        return 'Collector awaiting a status update', 'muted'
    fresh = stamp(cloud.get('updated_at'))
    state = clean(cloud.get('status', 'unknown')).upper()
    if fresh and time.time()-fresh > 180:
        state = 'STALE'
    if cloud.get('runner_pid') and state == 'RUNNING':
        script=str(Path(desk.config['cloud_file']).with_name('cloud_window.py')) if desk.config.get('cloud_file') else 'cloud_window.py'
        if not runner_matches(cloud['runner_pid'],script):state='STOPPED'
    return f"Cloud {state.lower()} · {cloud.get('captures', '?')} captures · {cloud.get('manual_ticks', '?')} rounds", 'good' if state == 'RUNNING' else 'warn'


def wrapped(text, width, limit=None):
    # Split by display columns, including wide Unicode characters.
    chunks = []
    for word in clean(text).split():
        while columns(word) > width:
            part = fit(word, width)
            chunks.append(part)
            word = word[len(part):]
        if not word:
            continue
        if chunks and columns(chunks[-1]+' '+word) <= width:
            chunks[-1] += ' '+word
        else:
            chunks.append(word)
    if limit and len(chunks) > limit:
        chunks = chunks[:limit]
        chunks[-1] = fit(chunks[-1], max(0,width-1))+'…'
    return chunks or ['']


def render(desk, width=110, height=40, page=0, paused=False, color=False, history=0, detail=None, group='All', selected=None, anchor=None, roster=False, dashboard=False, section=0, control_detail=False):
    if dashboard:
        return render_control(desk,width,height,color,section,control_detail,history),1
    width, height = max(20,width), max(8,height)
    inner = width-4
    now = time.time()
    lines = []
    def row(text='', tone=''):
        lines.append('  '+style(fit(text,inner),tone,color))
    workers = desk.filtered_workers(group)
    selected_worker = desk.workers.get(selected or detail) if (selected or detail) else None
    if selected_worker not in workers:
        selected_worker = workers[0] if workers else None
    counts = {key: sum(w.state(now)==key for w in desk.workers.values()) for key in ('RECENT','QUIET','IDLE','UNKNOWN')}
    unknown = f" / {counts['UNKNOWN']} unknown" if counts['UNKNOWN'] else ''
    providers = ' · '.join(f'{count} {name}' for name,count in desk.source_counts.items())
    row('WORKER FEED  /  SULAYMAN'+('   '+providers if width>=100 else ''), 'title')
    clock = datetime.now().astimezone().strftime('%H:%M:%S %Z')
    mode = 'STREAM PAUSED' if paused else 'LIVE'
    if width<70:
        row(f'{mode} · {len(desk.workers)} workers · {clock}','accent')
        row(f"{counts['RECENT']} recent · {counts['QUIET']} quiet · {counts['IDLE']} idle"+unknown,'muted')
    else:
        row(f"{mode}  ·  {len(desk.workers)} workers  ·  {counts['RECENT']} recent  /  {counts['QUIET']} quiet  /  {counts['IDLE']} idle"+unknown+f'  ·  {clock}', 'accent')
    total, published, candidate, baseline = desk.metrics()
    summary = f'Published data: {published:,}/{total:,} priced' if total and published is not None else 'Data checkpoint unavailable'
    if published is not None and baseline is not None:
        summary += f' (+{published-baseline:,})'
    if candidate is not None and published is not None and candidate > published:
        summary += f' · {candidate:,} pending'
    cloud, cloud_tone = cloud_summary(desk)
    if width<100:
        row(summary,'muted')
        row(cloud,cloud_tone)
    else:
        row(summary+'  |  '+cloud, 'muted')
    if desk.warning or desk.source_warnings:
        row(desk.warning or ' · '.join(desk.source_warnings), 'warn')
    filters = '  '.join('['+g+']' if g==group else g for g in GROUPS)
    row(filters,'label')
    row('─'*inner,'muted')
    if width >= 100:
        usage = [
            ('USAGE  ·  Newest worker updates appear at the bottom.','accent'),
            ('Space pause/resume   PgUp/PgDn history   g follow live   Tab change topic','normal'),
            ('d dashboard   w worker list   j/k select   Enter details   Esc back   q quit','muted'),
        ]
    else:
        usage = [
            ('USAGE · Space pause · g live','accent'),
            ('d dashboard · w workers · Enter read','normal'),
            ('Tab topics · PgUp/PgDn history','muted'),
            ('Esc back · q quit','muted'),
        ]
    budget = max(1,height-len(lines)-len(usage)-1)
    wide = width >= 100 and roster
    left_width = min(39, max(29,inner//3)) if wide else 0
    right_width = inner-left_width-3 if wide else inner
    left = []
    slots = max(1,(budget-3)//2) if not wide and roster else max(1,budget-10)
    index = workers.index(selected_worker) if selected_worker else 0
    offset = min(max(0,index-slots//2),max(0,len(workers)-slots))
    # Legacy paging remains available without moving the selection on live updates.
    if page and not selected:
        offset = min(page*slots,max(0,len(workers)-slots))
    desk.visible_workers = workers[offset:offset+slots]
    if wide:
        left.append((f'WORKERS {len(workers)} · X Codex / C Claude','accent'))
        for worker in desk.visible_workers:
            state = worker.state(now)
            dot = {'RECENT':'●','QUIET':'○','IDLE':'·','UNKNOWN':'?'}[state]
            prefix = '›' if selected_worker is worker else ' '
            provider = {'Claude':'C','Collector':'J'}.get(worker.source,'X')
            age_text = age(now-worker.last) if worker.last else '—'
            name_width = left_width-len(age_text)-8
            label = fit(worker.name,name_width,True)
            label += ' '*max(0,name_width-columns(label))
            left.append((f'{prefix}{dot} {provider} {label} {age_text}', 'selected' if selected_worker is worker else ('muted' if state=='IDLE' else 'normal')))
        if len(workers)>slots:
            left.append((f'{offset+1}–{offset+len(desk.visible_workers)} / {len(workers)} · j/k to browse','muted'))
        left.append(('', ''))
        if selected_worker:
            left.append(('SELECTED · '+selected_worker.source.upper(),'label'))
            for part in wrapped(selected_worker.update,left_width,3):
                left.append((part,'normal'))
        left.append(('● recent  ○ quiet  · idle','muted'))
        left.append(('X Codex · C Claude · J collector','muted'))
    events = desk.events(group, selected_worker.id if detail and selected_worker else None)
    def admitted(event):
        return event.at<=anchor if isinstance(anchor,(int,float)) else event.key in anchor
    unread = sum(not admitted(event) for event in events) if anchor is not None else 0
    if anchor is not None:
        events = [event for event in events if admitted(event)]
    right = []
    if roster and not wide and not detail:
        right.append((f'WORKERS · {group.upper()} · {len(workers)}','accent'))
        for worker in desk.visible_workers:
            state = worker.state(now).lower()
            right.append((('› ' if worker is selected_worker else '')+worker.name, 'selected' if worker is selected_worker else 'normal'))
            right.append((f'{worker.source} · {state} · {age(now-worker.last) if worker.last else "?"} ago','muted'))
        right.append(('j/k choose · Enter read · w stream','label'))
    elif detail and selected_worker:
        right.append((selected_worker.name.upper(),'accent'))
        state = selected_worker.state(now).lower()
        right.append((f'{selected_worker.source} · {state} · written update {age(now-selected_worker.last_update)} ago','muted'))
        right.append(('', ''))
        right.append(('CURRENT FOCUS','label'))
        focus = events[0].text if anchor is not None and events else selected_worker.update
        right.extend((text,'normal') for text in wrapped(focus,right_width))
        right.append(('', ''))
        right.append(('PREVIOUS PROGRESS','label'))
        for event in events[1:]:
            right.append((datetime.fromtimestamp(event.at).strftime('%H:%M:%S'),'muted'))
            right.extend((text,'normal') for text in wrapped(event.text,right_width))
            right.append(('', ''))
        right = right[history:history+budget]
    else:
        mode = f'{unread} NEW · reading history' if anchor is not None else 'following live'
        scope = 'ALL WORKERS' if group=='All' else group.upper()
        right.append((f'{scope}  ·  STREAMING LIVE  ·  {mode}', 'accent'))
        content = []
        for event in reversed(events[:150]):
            # Events have a stable identity; only written updates and measured deltas enter the stream.
            clock = datetime.fromtimestamp(event.at).strftime('%H:%M:%S')
            tag = '  DONE' if event.kind=='done' else ''
            content.append((f'{clock}  {event.name}{tag}', 'good' if event.kind=='done' else 'label'))
            content.extend((text,'normal' if event.kind!='capture' else 'muted') for text in wrapped(event.text,right_width,5 if wide else 4))
            content.append(('', ''))
        if not content:
            content = [('Waiting for a written progress update.','muted')]
        available = max(1,budget-len(right))
        end = max(0,len(content)-history)
        content = content[max(0,end-available):end]
        if not history and events:
            while content and content[0][1] not in ('label','good'):
                content.pop(0)
        # Keep newest updates anchored to the bottom; older messages stay still while history is open.
        right.extend([('', '')]*max(0,available-len(content)))
        right.extend(content)
    for index in range(budget):
        if wide:
            lt,lc = left[index] if index<len(left) else ('','')
            rt,rc = right[index] if index<len(right) else ('','')
            lp = fit(lt,left_width)
            lp += ' '*max(0,left_width-columns(lp))
            lines.append('  '+style(lp,lc,color)+style(' │ ','muted',color)+style(fit(rt,right_width),rc,color))
        else:
            text,tone = right[index] if index<len(right) else ('','')
            row(text,tone)
    row('─'*inner,'muted')
    for text,tone in usage:
        row(text,tone)
    return '\n'.join(lines[:height]), max(1,math.ceil(len(workers)/slots))


def present(view, previous=None):
    """Repaint only changed terminal rows, avoiding a full-frame flash."""
    rows = view.split('\n')
    old = previous.split('\n') if previous is not None else []
    output = []
    if previous is None or len(old)!=len(rows):
        output.append('\x1b[2J')
    for index,line in enumerate(rows):
        if index>=len(old) or line!=old[index]:
            output.append(f'\x1b[{index+1};1H'+line+'\x1b[K')
    if output:
        sys.stdout.write(''.join(output))
        sys.stdout.flush()
    return view


def render_control(desk,width,height,color=False,section=0,expanded=False,scroll=0):
    width,height=max(20,width),max(12,height)
    inner=width-4
    lines=[]
    def row(text='',tone=''):
        lines.append('  '+style(fit(text,inner),tone,color))
    now=time.time()
    row('CONTROL DESK  /  FIELD GUIDE','title')
    row(f"{len(desk.workers)} workers · refresh 5s · {datetime.now().astimezone():%H:%M:%S}" if width<100 else f"{len(desk.workers)} workers tracked  ·  local status refreshed every 5s  ·  {datetime.now().astimezone():%H:%M:%S %Z}",'accent')
    row(desk.control_message or ('Select panel · Enter details · d stream' if width<100 else 'Select a panel for details. u refreshes the public cloud snapshot through the current guard.'),'muted')
    row('─'*inner,'muted')
    panels=list(desk.control.get('panels',[]))
    # Worker activity uses the same live source as the stream.
    count=sum(w.state(now)=='RECENT' for w in desk.workers.values())
    panels.insert(0,{'id':'workers','title':'Workers','state':'live','summary':f'{count} recent / {len(desk.workers)} tracked','details':[f'{w.name}: {w.state(now).lower()} · {w.tool or w.update}' for w in desk.ordered_workers()]})
    section%=max(1,len(panels))
    active=panels[section]
    footer=4
    budget=max(1,height-len(lines)-footer)
    def tone(state):
        state=str(state).lower()
        if state in ('ok','healthy','live','ready','running','pass'):
            return 'good'
        if any(key in state for key in ('error','fail','hold','block','paused','stale','warn')):
            return 'warn'
        return 'muted'
    if expanded:
        row(active['title'].upper()+'  ·  '+str(active.get('state','unknown')).upper(),tone(active.get('state')))
        detail=[]
        for part in wrapped(active.get('summary',''),inner):detail.append((part,'title'))
        detail.append(('', ''))
        for item in active.get('details',[]):
            for part in wrapped(str(item),inner):detail.append((part,'normal'))
            detail.append(('', ''))
        for item in active.get('actions',[]):
            for part in wrapped('Existing control: '+str(item),inner):detail.append((part,'label'))
        for text,kind in detail[scroll:scroll+max(0,budget-1)]:row(text,kind)
    else:
        columns_count=2 if width>=100 else 1
        card_width=(inner-3)//2 if columns_count==2 else inner
        card_height=6
        visible_rows=max(1,budget//card_height)
        selected_row=section//columns_count
        start_row=max(0,selected_row-visible_rows+1)
        start=start_row*columns_count
        displayed=panels[start:start+visible_rows*columns_count]
        for base in range(0,len(displayed),columns_count):
            cards=[]
            for number,panel in enumerate(displayed[base:base+columns_count],start+base):
                selected=number==section
                state=str(panel.get('state','unknown'))
                heading=('› ' if selected else '  ')+panel['title']+' · '+state.upper()
                card=[(heading,'selected' if selected else tone(state))]
                card.extend((part,'title') for part in wrapped(panel.get('summary','No status'),card_width,2))
                details=panel.get('details',[])
                if details:card.extend((part,'muted') for part in wrapped(str(details[0]),card_width,1))
                updated=panel.get('updated_at')
                if updated:
                    at=stamp(updated) if isinstance(updated,str) else updated
                    card.append(('Updated '+age(now-at)+' ago','muted'))
                card=card[:card_height-1]
                while len(card)<card_height:card.append(('', ''))
                cards.append(card)
            for index in range(card_height):
                if len(cards)==1 or columns_count==1:
                    text,kind=cards[0][index];row(text,kind)
                else:
                    left,lk=cards[0][index];right,rk=cards[1][index]
                    left=fit(left,card_width);left+=' '*max(0,card_width-columns(left))
                    lines.append('  '+style(left,lk,color)+style(' │ ','muted',color)+style(fit(right,card_width),rk,color))
    while len(lines)<height-footer:row()
    row('─'*inner,'muted')
    if width<100:
        row('USAGE · Tab/j/k panel · Enter details','accent')
        row('d stream · r refresh · u cloud','muted')
        row('↑/↓ read · Esc back · q quit','muted')
    else:
        row('USAGE · Tab or j/k select · Enter details · d stream','accent')
        row('↑/↓ read details · r local refresh · u cloud status · Esc back · q quit','muted')
        row('Collection and release controls stay with their existing owners.','muted')
    return '\n'.join(lines[:height])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=DEFAULT_CONFIG)
    parser.add_argument('--state-dir',default=str(HOME/'.codex'))
    parser.add_argument('--scope',choices=('all','collection'),help='All active teams (default), or configured collection roots')
    parser.add_argument('--once',action='store_true',help='Print one view')
    parser.add_argument('--stream',action='store_true',help='Append full written updates as they arrive')
    parser.add_argument('--dashboard',action='store_true',help='Open the control overview instead of the stream')
    parser.add_argument('--width',type=int)
    parser.add_argument('--height',type=int)
    args = parser.parse_args(argv)
    config = load_json(args.config)
    if args.scope:
        config['scope'] = args.scope
    if config.get('scope')=='collection':
        config['include_claude'] = False
    desk = Desk(config,args.state_dir)
    desk.poll()
    if args.once or (not (sys.stdout.isatty() and sys.stdin.isatty()) and not args.stream):
        size = shutil.get_terminal_size((120,44))
        print(render(desk,args.width or size.columns,args.height or max(size.lines,44),dashboard=args.dashboard)[0])
        return 0
    if args.stream:
        def emit(event,backfill=False):
            name = clean(event.name)
            tag = '  PRIOR UPDATE' if backfill else ('  DONE' if event.kind=='done' else '')
            print(f"\n{datetime.fromtimestamp(event.at):%H:%M:%S}  {name}"+tag,flush=True)
            width = max(20,shutil.get_terminal_size((100,40)).columns-4)
            for line in wrapped(event.text,width):
                print('  '+line,flush=True)
        initial = desk.events()
        seen = {event.key for event in initial}
        watermark = max((event.at for event in initial),default=0)
        for event in reversed(initial[:6]):
            emit(event)
        try:
            while True:
                desk.poll()
                for event in reversed(desk.events()):
                    if event.key not in seen:
                        emit(event,event.at<watermark)
                        watermark = max(watermark,event.at)
                        seen.add(event.key)
                time.sleep(1)
        except (KeyboardInterrupt,BrokenPipeError):
            return 0
    previous_terminal = termios.tcgetattr(sys.stdin)
    group,selected,detail = 'All',None,None
    paused,history,anchor,roster = False,0,None,False
    dashboard,section,control_detail = args.dashboard,0,False
    last_view = None
    source_path = Path(__file__).resolve()
    files = [source_path,source_path.with_name('scraper_feed_sources.py'),source_path.with_name('scraper_feed_control.py'),source_path.with_name('scraper_feed_snapshot.py')]
    versions = [p.stat().st_mtime_ns if p.exists() else 0 for p in files]
    reload_source = False
    try:
        tty.setcbreak(sys.stdin.fileno())
        sys.stdout.write('\x1b[?1049h\x1b[?25l\x1b]0;Worker Feed\x07')
        while True:
            desk.poll()  # Pause freezes reading, while incoming updates continue to buffer.
            workers = desk.filtered_workers(group)
            if not selected or selected not in {w.id for w in workers}:
                selected = workers[0].id if workers else None
            size = shutil.get_terminal_size((120,44))
            height = args.height or size.lines
            view,pages = render(desk,args.width or size.columns,height,paused=paused,color='NO_COLOR' not in os.environ,history=history,detail=detail,group=group,selected=selected,anchor=anchor,roster=roster,dashboard=dashboard,section=section,control_detail=control_detail)
            last_view = present(view,last_view)
            current_versions = [p.stat().st_mtime_ns if p.exists() else 0 for p in files]
            if current_versions!=versions:
                reload_source = True
                break
            if not select.select([sys.stdin],[],[],1)[0]:
                continue
            key = os.read(sys.stdin.fileno(),32)
            if key in (b'q',b'\x03'):
                break
            if key==b'd':
                dashboard=not dashboard
                history,control_detail=0,False
                continue
            if dashboard:
                if key in (b'\t',b'j',b'k'):
                    section=(section+(-1 if key==b'k' else 1))%max(1,len(desk.control.get('panels',[]))+1)
                    history=0
                elif key in (b'\r',b'\n'):
                    control_detail=not control_detail
                    history=0
                elif key==b'\x1b':
                    if control_detail:control_detail=False
                    else:dashboard=False
                    history=0
                elif key in (b'\x1b[A',b'\x1b[B'):
                    history=max(0,history+(1 if key==b'\x1b[B' else -1))
                elif key==b'r':
                    desk.control_at=0
                    desk.discovered=0
                elif key==b'u':
                    desk.refresh_cloud_status()
                continue
            if key in (b' ',b'p'):
                paused = not paused
                anchor = frozenset(event.key for event in desk.events(group)) if paused else None
                history = 0
            elif key in (b'g',b'r'):
                paused,anchor,history = False,None,0
                desk.discovered = 0
            elif key in (b'\t',b'f'):
                group = GROUPS[(GROUPS.index(group)+1)%len(GROUPS)]
                selected,detail,history,anchor,paused = None,None,0,None,False
            elif key==b'a':
                group,selected,detail = 'All',None,None
            elif key==b'w':
                roster = not roster
                detail,history = None,0
            elif key==b'\x1b':
                detail,history,anchor,paused = None,0,None,False
            elif key in (b'\r',b'\n'):
                detail = None if detail else selected
                history = 0
            elif key in (b'j',b'k',b'\x1b[A',b'\x1b[B',b'n',b'b'):
                if detail and key in (b'\x1b[A',b'\x1b[B'):
                    history = max(0,history+(1 if key==b'\x1b[B' else -1))
                elif workers:
                    index = next((i for i,w in enumerate(workers) if w.id==selected),0)
                    step = max(1,len(desk.visible_workers)) if key in (b'n',b'b') else 1
                    index = (index+(step if key in (b'j',b'\x1b[B',b'n') else -step))%len(workers)
                    selected = workers[index].id
                    if detail:
                        detail,history = selected,0
            elif key in (b'\x1b[5~',b'\x1b[6~'):
                if anchor is None:
                    anchor = frozenset(event.key for event in desk.events(group))
                history = max(0,history+(max(4,height//3) if key==b'\x1b[5~' else -max(4,height//3)))
                if not history and not paused:
                    anchor = None
            elif key in (b'1',b'2',b'3',b'4',b'5',b'6',b'7'):
                index = int(key)-1
                if index<len(desk.visible_workers):
                    selected = desk.visible_workers[index].id
                    detail,history = selected,0
    except KeyboardInterrupt:
        pass
    finally:
        desk.close_control_job()
        termios.tcsetattr(sys.stdin,termios.TCSADRAIN,previous_terminal)
        sys.stdout.write('\x1b[?25h\x1b[?1049l')
        sys.stdout.flush()
    if reload_source:
        os.execv(sys.executable,[sys.executable,str(Path(__file__).resolve()),*sys.argv[1:]])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
