"""Lifecycle for the authorized local scraper and loopback control dashboard."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import plistlib
import re
import sqlite3
import subprocess
import time

PROJECT = Path('/Users/sulaymanbowles/Projects/CodexWork/fg/decision-intelligence-20261129')
BASE = PROJECT / 'coverage-closure-20261130/sources/north-texas'
STATE = BASE / 'autonomous'
WORKER = BASE / 'autonomous_worker.py'
RUNTIME = Path(__file__).with_name('scraper_runtime.py')
PYTHON = Path('/Users/sulaymanbowles/Projects/CodexWork/field-guide-data-collection-20261118/standing/.venv-llm/bin/python')
WEB = Path(__file__).with_name('scraper_feed_web.py')
WORKER_LABEL = 'com.sulayman.fieldguide.autonomous-sources'
WEB_LABEL = 'com.sulayman.fieldguide.scraper-dashboard'
AGENTS = Path.home() / 'Library/LaunchAgents'


def execute(argv, *, timeout=20, check=True, cwd=BASE):
    result = subprocess.run([str(x) for x in argv], capture_output=True, text=True,
                            timeout=timeout, cwd=cwd)
    if check and result.returncode:
        raise RuntimeError('Command failed: ' + str(argv[0]) + ' (exit ' + str(result.returncode) + ')')
    return result


def target(label):
    return f'gui/{os.getuid()}/{label}'


def launch_status(label):
    result = execute(['/bin/launchctl', 'print', target(label)], check=False)
    pid = re.search(r'^\s*pid = (\d+)', result.stdout, re.M)
    state = re.search(r'^\s*state = ([a-z ]+)', result.stdout, re.M)
    return {'label': label, 'loaded': result.returncode == 0,
            'pid': int(pid[1]) if pid else None,
            'state': state[1].strip() if state else None}


def service_definition(label):
    if label == WORKER_LABEL:
        args = [str(PYTHON), '-B', str(RUNTIME), 'serve',
                '--max-requests', '0', '--max-bytes', '0']
    elif label == WEB_LABEL:
        args = [str(PYTHON), '-B', str(WEB), '--port', '8395']
    else:
        raise ValueError('Unknown service')
    return {'Label': label, 'ProgramArguments': args,
            'WorkingDirectory': str(BASE if label == WORKER_LABEL else WEB.parent.parent),
            'RunAtLoad': True, 'KeepAlive': {'SuccessfulExit': False},
            'ThrottleInterval': 60, 'ExitTimeOut': 60, 'Nice': 10, 'Umask': 63,
            'EnvironmentVariables': {'PATH': '/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin',
                                     'PYTHONUNBUFFERED': '1', 'PYTHONDONTWRITEBYTECODE': '1',
                                     'FG_NET_GUARD_STATE': str(PROJECT / 'network-guard'),
                                     'FG_NET_GUARD_SPACING': '0.15',
                                     'FG_NET_GUARD_DEADLINE': '0'},
            'StandardOutPath': str(STATE / (label + '.stdout.log')),
            'StandardErrorPath': str(STATE / (label + '.stderr.log'))}


def install(label):
    STATE.mkdir(parents=True, exist_ok=True)
    AGENTS.mkdir(parents=True, exist_ok=True)
    expected = service_definition(label)
    path = AGENTS / (label + '.plist')
    if path.exists():
        current = plistlib.loads(path.read_bytes())
        allowed = [expected['ProgramArguments']]
        if label == WORKER_LABEL:
            legacy = list(expected['ProgramArguments'])
            legacy[2] = str(WORKER)
            allowed.append(legacy)
            capped = list(legacy)
            capped[-3], capped[-1] = '500', '67108864'
            allowed.append(capped)
        if current.get('Label') != label or current.get('ProgramArguments') not in allowed:
            raise RuntimeError('Existing service has different ownership or arguments')
    temporary = path.with_suffix('.plist.tmp')
    temporary.write_bytes(plistlib.dumps(expected))
    temporary.chmod(0o600)
    temporary.replace(path)
    execute(['/usr/bin/plutil', '-lint', path])
    if not launch_status(label)['loaded']:
        execute(['/bin/launchctl', 'bootstrap', f'gui/{os.getuid()}', path])
    else:
        execute(['/bin/launchctl', 'kickstart', target(label)])
    return launch_status(label)


def persist_control(action):
    # This writes control.json before any service termination. The worker owns
    # its source transaction and flushes the outcome in its SIGTERM handler.
    execute([PYTHON, '-B', WORKER, action])


def wait_unloaded(label, timeout=65):
    deadline = time.monotonic() + timeout
    while True:
        current = launch_status(label)
        if not current['loaded']:
            return current
        if time.monotonic() >= deadline:
            raise RuntimeError('Service is still terminating; preserve pause and retry status')
        time.sleep(0.1)


def change(action):
    if action in ('install', 'resume'):
        persist_control('resume')
        return install(WORKER_LABEL)
    if action == 'pause':
        persist_control('pause')
        return launch_status(WORKER_LABEL)
    if action == 'stop':
        persist_control('stop')
        if launch_status(WORKER_LABEL)['loaded']:
            execute(['/bin/launchctl', 'bootout', target(WORKER_LABEL)], timeout=70)
        return wait_unloaded(WORKER_LABEL)
    raise ValueError('Unknown control')


def recover_expired(path, now):
    # Recover only expired claims. Holds, review decisions, retry backoff,
    # attempt reservations and daily budget counters are preserved.
    with closing(sqlite3.connect(path, timeout=10)) as database, database:
        cursor = database.execute("""UPDATE jobs
            SET state=CASE WHEN attempts>=3 THEN 'review' ELSE 'retry' END,
                owner=NULL, lease_until=NULL
            WHERE state='leased' AND lease_until<?
              AND host NOT IN (SELECT host FROM holds)""", (now,))
        return cursor.rowcount


def status():
    snapshot = json.loads((STATE / 'status.json').read_text()) if (STATE / 'status.json').exists() else {}
    safe = {key: snapshot[key] for key in ('schema', 'updated_at', 'jobs', 'by_state',
            'indexed_documents', 'held_hosts', 'usage_day', 'reserved_attempts',
            'captured_bytes', 'pid', 'running', 'until', 'waiting', 'last_result') if key in snapshot}
    control = json.loads((STATE / 'control.json').read_text()) if (STATE / 'control.json').exists() else {}
    pipeline = json.loads((STATE / 'pipeline-status.json').read_text()) if (STATE / 'pipeline-status.json').exists() else {}
    return {'worker': launch_status(WORKER_LABEL), 'dashboard': launch_status(WEB_LABEL),
            'queue': safe, 'paused': control.get('paused', False),
            'pipeline': pipeline, 'url': 'http://127.0.0.1:8395'}


def agents_control(enabled):
    path = STATE / 'control.json'
    control = json.loads(path.read_text()) if path.exists() else {}
    control['agents_enabled'] = enabled
    temporary = path.with_suffix('.agents.tmp')
    temporary.write_text(json.dumps(control))
    temporary.chmod(0o600)
    temporary.replace(path)
    return {'agents_enabled': enabled}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('install', 'install-web', 'resume', 'pause', 'stop', 'status', 'qa', 'requeue', 'agents-pause', 'agents-resume'))
    action = parser.parse_args().action
    if action in ('install', 'resume', 'pause', 'stop'):
        result = change(action)
    elif action == 'install-web':
        result = install(WEB_LABEL)
    elif action == 'requeue':
        result = {'recovered_expired_claims': recover_expired(STATE / 'queue.sqlite', time.time())}
    elif action in ('agents-pause', 'agents-resume'):
        result = agents_control(action == 'agents-resume')
    elif action == 'qa':
        execute([PYTHON, '-B', '-m', 'unittest', 'test_quote_queue', 'test_queue_quality', 'test_autonomous_worker'], timeout=20)
        execute([PYTHON, '-B', '-m', 'unittest', 'test_scraper_supervisor', 'test_scraper_service', 'test_scraper_feed_web'], timeout=20, cwd=WEB.parent)
        result = {'ok': True, 'checks': 'acquisition, scope, extraction, agent leases and service lifecycle'}
    else:
        result = status()
    print(json.dumps(result))


if __name__ == '__main__':
    main()
