"""Read-only local worker adapters for the collection desk.

Claude registrations identify live sessions; transcripts supply only visible
assistant text and safe activity labels. Nothing here starts or contacts a worker.
"""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess


def _epoch(value):
    if isinstance(value, (int, float)):
        return value / 1000 if value > 100_000_000_000 else float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
        except ValueError:
            pass
    return 0.0


def _processes():
    """One bounded process snapshot, including start time to reject reused PIDs."""
    environment = os.environ.copy()
    environment['TZ'] = 'UTC'
    try:
        output = subprocess.run(
            ['ps', '-axo', 'pid=,lstart=,comm='], capture_output=True, text=True,
            timeout=2, check=True, env=environment,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    rows = {}
    for line in output.splitlines():
        parts = line.split(None, 6)
        if len(parts) == 7 and parts[0].isdigit():
            rows[int(parts[0])] = {'started': ' '.join(parts[1:6]), 'command': parts[6]}
    return rows


def discover_claude(home: Path, now: float, recent_hours=4):
    """Find PID-backed registrations, including older sessions explicitly idle.

    Registration age alone cannot establish a stopped session. A valid live
    process and matching process-start identity take precedence over recent_hours.
    The caller can put old idle sessions in its own idle/archive view.
    """
    home = Path(home)
    registrations = home / '.claude/sessions'
    processes = _processes()
    result = []
    for path in registrations.glob('*.json'):
        try:
            if path.stat().st_size > 65_536:
                continue
            metadata = json.loads(path.read_text())
            if not isinstance(metadata, dict):
                continue
            pid = int(metadata['pid'])
            process = processes.get(pid)
            session = metadata['sessionId']
            cwd = metadata['cwd']
            if not process or Path(process['command']).name != 'claude':
                continue
            if not isinstance(session, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', session):
                continue
            if not isinstance(cwd, str) or not Path(cwd).is_absolute():
                continue
            expected_start = metadata.get('procStart')
            if expected_start and ' '.join(str(expected_start).split()) != process['started']:
                continue
            slug = re.sub(r'[^a-zA-Z0-9-]', '-', cwd)
            transcript = home / '.claude/projects' / slug / (session + '.jsonl')
            if not transcript.is_file():
                continue
            label = metadata.get('name') or 'Claude session ' + session[:8]
            if not isinstance(label, str):
                label = 'Claude session ' + session[:8]
            result.append({
                'id': 'claude:' + session,
                'rollout_path': str(transcript),
                'name': label,
                'title': label,
                'agent_path': '',
                'updated_at': _epoch(metadata.get('updatedAt')),
                'source': 'Claude',
                'status': metadata.get('status') if isinstance(metadata.get('status'), str) else 'unknown',
                'status_at': _epoch(metadata.get('statusUpdatedAt') or metadata.get('updatedAt')),
                'pid': pid,
                'cwd': cwd,
            })
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return sorted(result, key=lambda row: (-row['updated_at'], row['id']))


def _tool_label(name):
    name = str(name).lower()
    if name in ('bash', 'shell', 'exec'):
        return 'Working in the terminal'
    if name in ('read', 'glob', 'grep'):
        return 'Reading project files'
    if name in ('write', 'edit', 'multiedit', 'notebookedit'):
        return 'Updating project files'
    if name in ('agent', 'task') or 'spawn' in name:
        return 'Coordinating a worker'
    if 'askuserquestion' in name:
        return 'Waiting for input'
    if any(part in name for part in ('todowrite', 'update_plan')):
        return 'Updating the work plan'
    if any(part in name for part in ('chrome', 'browser', 'webfetch', 'websearch')):
        return 'Checking a source'
    return 'Using a tool'


def claude_events(record):
    """Convert one transcript row without reading private or tool-result content."""
    if not isinstance(record, dict) or record.get('type') != 'assistant':
        return []
    message = record.get('message')
    if not isinstance(message, dict) or message.get('role', 'assistant') != 'assistant':
        return []
    content = message.get('content')
    if not isinstance(content, list):
        return []
    at = _epoch(record.get('timestamp'))
    if not at:
        return []
    texts = []
    activities = []
    finished = message.get('stop_reason') == 'end_turn'
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get('type') == 'text' and isinstance(block.get('text'), str):
            public = re.sub(r'^\s*::browser-complete\{[^\n]*\}\s*$', '', block['text'], flags=re.MULTILINE).strip()
            if public:
                texts.append(public)
        elif block.get('type') == 'tool_use':
            activities.append({'at': at, 'kind': 'activity', 'text': _tool_label(block.get('name', '')), 'finished': False})
    events = []
    if texts:
        events.append({'at': at, 'kind': 'update', 'text': '\n'.join(texts), 'finished': finished})
    events.extend(activities)
    if not events and finished:
        events.append({'at': at, 'kind': 'state', 'text': 'Turn finished', 'finished': True})
    return events
