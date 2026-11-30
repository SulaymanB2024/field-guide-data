"""Read-only operational snapshots for Worker Feed. Never executes controls."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import time
import sys
import ctypes

_mach = None
_host = None


def _cpu_ticks():
    """Read aggregate Darwin CPU ticks (HOST_CPU_LOAD_INFO, four CPU states)."""
    global _mach,_host
    if sys.platform!='darwin':return None
    try:
        if _mach is None:
            _mach=ctypes.CDLL('/usr/lib/libSystem.B.dylib')
            _mach.mach_host_self.restype=ctypes.c_uint
            _host=_mach.mach_host_self()
            _mach.host_statistics.argtypes=[ctypes.c_uint,ctypes.c_int,ctypes.c_void_p,ctypes.POINTER(ctypes.c_uint)]
            _mach.host_statistics.restype=ctypes.c_int
        ticks=(ctypes.c_uint*4)();count=ctypes.c_uint(4)
        if _mach.host_statistics(_host,3,ctypes.byref(ticks),ctypes.byref(count))==0 and count.value==4:
            return tuple(ticks)
    except (OSError,AttributeError):pass
    return None


def _epoch(value):
    if isinstance(value, (float, int)):
        return value / 1000 if value > 100_000_000_000 else float(value)
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError):
        return 0.0


def _safe(value):
    text = ''.join(c for c in str(value) if c.isprintable())
    text = re.sub(r'(?i)((?:token|password|secret|api[_-]?key)\s*[=:]\s*)[^\s,;]+', r'\1[redacted]', text)
    return text[:220]


class ControlReader:
    def __init__(self, config, home=Path.home()):
        self.config = config
        self.control = config.get('control', {})
        self.home = Path(home)
        self.max_age = self.control.get('max_age_seconds', 300)
        self.cpu_previous = None

    def _read(self, value, now):
        if not value:
            return {}, 0, 'missing', 'No snapshot configured.'
        path = Path(value).expanduser()
        try:
            stat = path.stat()
            if stat.st_size > 2_000_000:
                return {}, stat.st_mtime, 'unknown', 'Snapshot exceeds the bounded reader size.'
            data = json.loads(path.read_text())
            if not isinstance(data, dict):
                return {}, stat.st_mtime, 'unknown', 'Unrecognized snapshot format.'
            at = next((_epoch(data[key]) for key in ('updated_at', 'updated_at_utc', 'updated_utc', 'checked_at', 'timestamp') if _epoch(data.get(key))), stat.st_mtime)
            return data, at, 'stale' if now-at > self.max_age else '', ''
        except FileNotFoundError:
            return {}, 0, 'missing', 'Configured snapshot is absent.'
        except (OSError, ValueError, TypeError):
            return {}, 0, 'unknown', 'Snapshot is temporarily unreadable.'

    @staticmethod
    def _panel(key, title, state, summary, at=0, details=None, actions=None):
        row = {'id': key, 'title': title, 'state': state, 'summary': _safe(summary), 'details': [_safe(v) for v in (details or [])][:12], 'updated_at': at}
        if actions:
            row['actions'] = actions
        return row

    def _queue(self, now):
        value = self.control.get('queue_file')
        if value and str(value).endswith(('.sqlite', '.sqlite3', '.db')):
            return self._sqlite_queue(Path(value).expanduser(), now)
        data, at, fault, reason = self._read(value, now)
        if not data:
            return self._panel('queue', 'Collection queue', fault, reason, at), data
        sources = data.get('sources')
        if not isinstance(sources, list):
            return self._panel('queue', 'Collection queue', fault or 'unknown', 'No recognized queue schema.', at), data
        sources = [s for s in sources if isinstance(s, dict)]
        paused = sum(bool(s.get('paused')) for s in sources)
        due = sum(1 for s in sources if not s.get('paused') and s.get('next_due') is not None and _epoch(s.get('next_due')) <= now)
        errors = sum(bool(s.get('consecutive_failures', 0)) for s in sources)
        partial = bool(data.get('next_after'))
        summary = f'{len(sources)} sources shown · {due} due · {paused} paused'
        enrolled=data.get('collector',{}).get('enrolled_count')
        if isinstance(enrolled,int):summary=f'{enrolled:,} enrolled · '+summary
        details = [f'{errors} sources on this page have consecutive failures.']
        if 'queued_backfills' in data:
            details.append(f"{data['queued_backfills']} archive backfills queued across the collector.")
        if partial:
            details.append('Paginated snapshot: source counts describe this page only.')
        return self._panel('queue', 'Collection queue', fault or ('partial' if partial else 'ready'), summary, at, details), data

    def _sqlite_queue(self, path, now):
        """Only the proven Field Guide raw-collector schema is recognized."""
        if not path.is_file():
            return self._panel('queue', 'Collection queue', 'missing', 'Configured queue database is absent.'), {}
        try:
            started = time.monotonic()
            with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=.15)) as db:
                db.row_factory = sqlite3.Row
                db.set_progress_handler(lambda: int(time.monotonic()-started > .2), 1000)
                columns = {r[1] for r in db.execute('PRAGMA table_info(source_state)')}
                job_columns = {r[1] for r in db.execute('PRAGMA table_info(jobs)')}
                if not {'id', 'paused', 'next_due', 'pause_reason', 'consecutive_failures'} <= columns or 'finished_run' not in job_columns:
                    return self._panel('queue', 'Collection queue', 'unknown', 'Database schema is not a recognized collector queue.'), {}
                total, paused, due = db.execute('SELECT COUNT(*), COALESCE(SUM(paused!=0),0), COALESCE(SUM(paused=0 AND next_due<=?),0) FROM source_state', (int(now*1000),)).fetchone()
                queued = db.execute('SELECT COUNT(*) FROM jobs WHERE finished_run IS NULL').fetchone()[0]
                sources = [dict(r) for r in db.execute('SELECT id,paused,pause_reason,consecutive_failures FROM source_state WHERE paused!=0 OR consecutive_failures>0 ORDER BY id LIMIT 12')]
            # An open SQLite database may have WAL changes newer than the main file.
            times = [p.stat().st_mtime for p in (path, Path(str(path)+'-wal')) if p.exists()]
            at = max(times)
            fault = 'stale' if now-at > self.max_age else 'ready'
            return self._panel('queue', 'Collection queue', fault, f'{total} sources · {due} due · {paused} paused · {queued} backfills', at), {'sources': sources, 'queued_backfills': queued, '_sqlite': True}
        except (OSError, sqlite3.Error):
            return self._panel('queue', 'Collection queue', 'unknown', 'Queue is unavailable or exceeded its bounded query window.'), {}

    def _transport(self, now):
        data, at, fault, reason = self._read(self.control.get('transport_file'), now)
        guard, guard_at, guard_fault, guard_reason = self._read(self.control.get('guard_file'), now) if self.control.get('guard_file') else ({},0,'','')
        details = []
        if not data:
            if guard:
                details.append('Guard snapshot '+(guard_fault or f'sampled {max(0,int(now-guard_at))}s ago')+'. Transport health remains unknown.')
                if guard.get('last_error'):
                    details.append('Last reported guard error: '+str(guard['last_error']))
            combined = {**guard, '_guard_at':guard_at, '_guard_state':guard_fault}
            return self._panel('transport', 'Transport and guard', fault, reason, at,details), combined
        if self.control.get('guard_file'):
            details.append(f'Transport health sampled {max(0,int(now-at))}s ago; guard '+(guard_fault or f'sampled {max(0,int(now-guard_at))}s ago')+'.')
        combined = {**guard, **data}
        combined['_guard_at'] = guard_at or at
        combined['_guard_state'] = guard_fault or fault
        for key in ('paused','transfer_paused','waiting_reason','last_error','transfer_pause_reason','transport_failures','cooldown_until','holder','host_holds','attestation_error'):
            if key in guard:
                combined[key] = guard[key]
        state = 'unknown'
        if combined.get('paused') or combined.get('transfer_paused'):
            state = 'paused'
        elif combined.get('waiting_reason') or combined.get('cooldown_until', 0) > now:
            state = 'waiting'
        elif data.get('models_transport_healthy') is True:
            state = 'healthy'
        elif data.get('models_transport_healthy') is False:
            state = 'blocked'
        summary = data.get('mode') or combined.get('waiting_reason') or 'Shared outbound guard; health not reported'
        for key, label in [('waiting_reason', 'Waiting'), ('last_error', 'Last error'), ('transfer_pause_reason', 'Transfer hold'), ('transport_failures', 'Transport failures')]:
            if combined.get(key) is not None:
                details.append(f'{label}: {combined[key]}')
        if isinstance(combined.get('holder'), dict):
            details.append('Last reported lease: '+str(combined['holder'].get('label', 'unlabelled')))
        if data.get('expires_at_epoch', now+1) <= now:
            fault = 'stale'
        if not fault and guard_fault:
            state = 'partial'
        actions = [a for a in self.control.get('guard_actions', []) if a in ('pause', 'resume')]
        return self._panel('transport', 'Transport and guard', fault or state, summary, min(at,guard_at) if guard_at else at, details, actions), combined

    def _errors(self, queue, transport, queue_panel, transport_panel):
        sources = [s for s in queue.get('sources',[]) if isinstance(s,dict) and isinstance(s.get('consecutive_failures'),(int,float)) and s['consecutive_failures']>0]
        details = [f"Source {s.get('id','unknown')}: {s['consecutive_failures']} consecutive failures; {s.get('last_outcome','outcome not supplied')}" for s in sources[:8]]
        guard_errors = []
        for key in ('last_error','attestation_error'):
            if transport.get(key):
                guard_errors.append(transport[key])
                details.append(key.replace('_',' ')+': '+str(transport[key]))
        if queue.get('next_after') or queue.get('_sqlite'):
            details.append('Source error details describe only the supplied/bounded queue records.')
        old = queue_panel['state']=='stale' or transport.get('_guard_state')=='stale'
        state = 'stale' if old else 'reported' if sources or guard_errors else 'quiet' if queue or transport else 'unknown'
        summary = f'{len(sources)} failing sources shown · {len(guard_errors)} reported guard errors' if sources or guard_errors else 'No errors in the supplied snapshots.' if queue or transport else 'Error inventory unavailable.'
        times = [v for v in (queue_panel['updated_at'],transport.get('_guard_at',transport_panel['updated_at'])) if v]
        return self._panel('errors','Errors',state,summary,min(times) if times else 0,details)

    def _holds(self, queue, transport, at, state):
        source_holds = [s for s in queue.get('sources', []) if isinstance(s, dict) and s.get('paused')]
        explicit_hosts = transport.get('host_holds')
        host_count = len(explicit_hosts) if isinstance(explicit_hosts, (dict, list)) else None
        details = [f"Source {s.get('id','unknown')}: {s.get('pause_reason') or 'paused; reason not recorded'}" for s in source_holds[:8]]
        if isinstance(explicit_hosts, dict):
            details.extend(f'Host {host}: {reason}' for host, reason in list(explicit_hosts.items())[:4])
        if queue.get('next_after') or queue.get('_sqlite'):
            details.append('Held-source details are bounded; inspect the owning queue for complete records.')
        if not queue and explicit_hosts is None:
            return self._panel('holds', 'Source and host holds', 'unknown', 'Hold inventory unavailable.', at)
        summary = f'{len(source_holds)} source holds shown · '+(f'{host_count} explicit host holds' if host_count is not None else 'host holds not reported')
        visibility = state if state in ('stale','missing','unknown','partial') else ('held' if source_holds or host_count else 'partial' if host_count is None else 'ready')
        return self._panel('holds', 'Source and host holds', visibility, summary, at, details)

    def _budget(self, now, queue, run, queue_panel):
        data, at, fault, reason = self._read(self.control.get('budget_file'), now)
        if not data:
            data = queue
            at = queue_panel['updated_at'] if data else 0
            fault = queue_panel['state'] if data and queue_panel['state'] in ('stale','missing','unknown') else '' if data else fault
        usage, limits = data.get('daily_usage', {}), data.get('limits', {})
        if not limits:
            capacity = run.get('cloud_capacity', {})
            limits = {'origin_requests_per_day': capacity.get('daily_origin_requests'), 'captured_bytes_per_day': capacity.get('daily_captured_bytes'), 'unique_body_bytes': capacity.get('storage_cap')}
        remaining, details = {}, []
        for used_key, limit_key, label in [('origin_requests', 'origin_requests_per_day', 'Origin requests'), ('captured_bytes', 'captured_bytes_per_day', 'Captured bytes')]:
            used, ceiling = usage.get(used_key), limits.get(limit_key)
            if isinstance(used, (int,float)) and isinstance(ceiling, (int,float)):
                remaining[used_key] = max(0, ceiling-used)
                details.append(f'{label}: {used:,} / {ceiling:,}; {max(0,ceiling-used):,} remaining.')
            elif isinstance(ceiling, (int,float)):
                details.append(f'{label} ceiling: {ceiling:,}; current usage unavailable.')
        stored, cap = data.get('collector',{}).get('unique_bytes'), limits.get('unique_body_bytes')
        if isinstance(stored,(int,float)) and isinstance(cap,(int,float)):
            remaining['storage_bytes'] = max(0,cap-stored)
            details.append(f'Compressed body storage: {stored:,} / {cap:,} bytes.')
        state = fault or ('exhausted' if remaining and min(remaining.values())<=0 else 'ready' if remaining else 'unknown')
        summary = (f"Last record: {remaining['origin_requests']:,} requests remaining" if state=='stale' else f"{remaining['origin_requests']:,} origin requests remaining today") if 'origin_requests' in remaining else 'Current free-budget usage is unavailable.'
        if state=='stale':remaining={}
        return self._panel('budget','Collector budget',state,summary,at,details), remaining

    def poll(self, now=None):
        now = time.time() if now is None else now
        run, run_at, run_fault, _ = self._read(self.config.get('run_file'),now)
        queue_panel, queue = self._queue(now)
        transport_panel, transport = self._transport(now)
        pc, pc_at, pc_fault, pc_reason = self._read(self.control.get('pc_file'),now)
        pc_details = []
        for key,label in [('cpu_percent','CPU'),('active_workers','Active workers'),('running_jobs','Running jobs'),('queued_jobs','Queued jobs'),('memory_used_percent','Memory used'),('disk_free_bytes','Free disk bytes')]:
            if isinstance(pc.get(key),(int,float)):
                pc_details.append(f'{label}: {pc[key]:,}')
        pc_state = pc_fault or (pc.get('status') if isinstance(pc.get('status'),str) else 'unknown')
        pc_panel = self._panel('pc','Remote PC',pc_state,pc.get('hostname') or pc_reason or 'Snapshot present; health not reported.',pc_at,pc_details)
        try:
            disk = shutil.disk_usage(self.home)
            load = os.getloadavg()
            local = {'hostname':socket.gethostname(),'load1':load[0],'load5':load[1],'cores':os.cpu_count(),'disk_free_bytes':disk.free,'disk_total_bytes':disk.total}
            ticks=_cpu_ticks()
            if ticks and self.cpu_previous:
                delta=[(a-b)%(2**32) for a,b in zip(ticks,self.cpu_previous)]
                if sum(delta):local['cpu_percent']=round(100*(sum(delta)-delta[2])/sum(delta),1)
            if ticks:self.cpu_previous=ticks
            cpu = f"CPU {local['cpu_percent']:.1f}% · " if 'cpu_percent' in local else 'CPU sampling · '
            local_panel = self._panel('local','Collection host · this Mac','sampled',cpu+f"load {load[0]:.1f} / {local['cores']} cores",now,[f"{disk.free/2**30:.1f} GiB disk free. CPU uses measured kernel tick deltas; first sample warms up."])
        except OSError:
            local = {}
            local_panel = self._panel('local','This Mac','unknown','Local resource sample unavailable.',now)
        budget_panel, remaining = self._budget(now,queue,run,queue_panel)
        cloud, cloud_at, cloud_fault, _ = self._read(self.config.get('cloud_file'),now)
        if cloud:
            budget_panel['details'].append(_safe(f"Manual cloud window: {cloud_fault or cloud.get('status','unknown')}; {cloud.get('captures','?')} captures; status sampled {max(0,int(now-cloud_at))}s ago."))
            if isinstance(cloud.get('deadline'),(int,float)):
                budget_panel['details'].append('Existing window deadline: '+datetime.fromtimestamp(cloud['deadline']).astimezone().isoformat(timespec='seconds'))
        qa, qa_at, qa_fault, qa_reason = self._read(self.control.get('qa_file') or self.config.get('run_file'),now)
        published = [(k,v) for k,v in qa.items() if k.startswith('published_') and isinstance(v,dict)]
        details = []
        state, summary = qa_fault or 'unknown', qa_reason or 'No recognized release checkpoint.'
        if published:
            key, checkpoint = published[-1]
            state = qa_fault or ('verified' if checkpoint.get('remote_verified') or checkpoint.get('data_state')=='remote verified' or checkpoint.get('state')=='remote verified' else 'reported')
            summary = key.replace('_',' ')+' · '+str(checkpoint.get('data_state',checkpoint.get('state','checkpoint recorded')))
            for field in ['csv_relations','foreign_key_relationships','violations','priced','priced_properties']:
                if field in checkpoint: details.append(field.replace('_',' ')+': '+str(checkpoint[field]))
            if isinstance(checkpoint.get('violations'),(int,float)) and checkpoint['violations'] > 0:
                state = qa_fault or 'blocked'
        owner = self.control.get('release_owner')
        if owner: details.append('Release owner: '+str(owner))
        qa_panel = self._panel('qa','QA and publication',state,summary,qa_at,details)
        holds_panel = self._holds(queue,transport,queue_panel['updated_at'] or transport_panel['updated_at'],queue_panel['state'])
        errors_panel = self._errors(queue,transport,queue_panel,transport_panel)
        panels=[queue_panel,local_panel,transport_panel,holds_panel,errors_panel,budget_panel,qa_panel]
        lane,lane_at,lane_fault,lane_reason=self._read(self.control.get('lane_queue_file'),now)
        if lane and lane.get('schema')=='north-texas-quote-queue/1':
            summary=f"{lane.get('property_count','?')} properties · {lane.get('eligible_source_count','?')} eligible URLs before live guard"
            facts=lane.get('ready_fact_types',{});execution=lane.get('execution',{})
            details=[str(lane.get('scope','Lane scope only')),
                     f"{lane.get('source_count','?')} approved source URLs. Source states: "+', '.join(f'{k} {v}' for k,v in lane.get('by_source_status',{}).items()),
                     'Ready facts: '+', '.join(f'{k} {v}' for k,v in facts.items())+'. Counts are facts, not new priced properties.',
                     'Execution: '+str(execution.get('status','unknown'))+'; running: '+str(execution.get('worker_running','unknown')),
                     'Source admission, holds, caps and budgets remain with the existing queue runner.']
            actions=[f"From {Path(self.control['lane_queue_file']).parent}: python3 quote_queue.py status",
                     'Read next six: python3 quote_queue.py next --max-sources 6',
                     'Existing finite runner, manual only: python3 quote_queue.py resume --max-sources 6 --seconds 300']
            panels.insert(1,self._panel('lane','North Texas queue','reported',summary,lane_at,details,actions))
        if self.control.get('pc_file'):panels.insert(1,pc_panel)
        return {'updated_at':now,'panels':panels,'usage':{'local':local,'remaining_budget':remaining}}
