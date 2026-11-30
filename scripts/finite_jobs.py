#!/usr/bin/env python3
"""Restart explicitly configured finite jobs; never run beyond their deadlines."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def write_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    os.replace(temporary, path)


def load_config(path):
    config = json.loads(path.read_text())
    if not isinstance(config.get('deadline'), (float, int)):
        raise ValueError('finite UTC epoch deadline required')
    names = set()
    for job in config['jobs']:
        if not job['name'].replace('-', '').replace('_', '').isalnum() or job['name'] in names:
            raise ValueError('unique simple job names required')
        names.add(job['name'])
        if not job['command'] or not Path(job['command'][0]).is_absolute():
            raise ValueError('absolute command executable required')
    return config


def paths(config, job):
    root = Path(config['state'])
    root.mkdir(parents=True, exist_ok=True)
    return root / (job['name'] + '.json'), root / (job['name'] + '.lock')


def previous(path):
    return json.loads(path.read_text()) if path.exists() else {}


def eligible(config, job, state, clock=None):
    clock = time.time() if clock is None else clock
    deadline = min(config['deadline'], job.get('deadline', config['deadline']))
    return (clock < deadline and state.get('status') != 'finished'
            and state.get('attempts', 0) < job.get('max_attempts', 4)
            and clock >= state.get('retry_after', 0))


def stop_group(child):
    if child.poll() is None:
        os.killpg(child.pid, signal.SIGTERM)
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait(timeout=10)


def run_job(config_path, name):
    config = load_config(config_path)
    job = next(j for j in config['jobs'] if j['name'] == name)
    state_path, lock_path = paths(config, job)
    with lock_path.open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        state = previous(state_path)
        if not eligible(config, job, state):
            return
        deadline = min(config['deadline'], job.get('deadline', config['deadline']))
        state.update(attempts=state.get('attempts', 0) + 1, status='running',
                     started_at=time.time(), runner_pid=os.getpid())
        write_json(state_path, state)
        environment = os.environ.copy()
        environment.update(config.get('environment', {}))
        environment.update(job.get('environment', {}))
        environment['FG_NET_GUARD_DEADLINE'] = str(deadline)
        child = None
        def cancelled(signum, frame):
            raise SystemExit(128 + signum)
        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, cancelled)
        try:
            with Path(job['log']).open('a') as log:
                child = subprocess.Popen(job['command'], cwd=job['cwd'], env=environment,
                                         stdout=log, stderr=subprocess.STDOUT,
                                         start_new_session=True, stdin=subprocess.DEVNULL)
                state['child_pid'] = child.pid
                write_json(state_path, state)
                while child.poll() is None and time.time() < deadline:
                    time.sleep(min(2, max(0.01, deadline - time.time())))
                if child.poll() is None:
                    stop_group(child)
                    state['status'] = 'deadline'
                else:
                    state['status'] = 'finished' if child.returncode == 0 else 'retry'
                state['returncode'] = child.returncode
        except BaseException as error:
            state.update(status='retry', error=type(error).__name__ + ': ' + str(error)[:300])
            raise
        finally:
            if child:
                stop_group(child)
            state.update(ended_at=time.time(), retry_after=time.time() + job.get('retry_seconds', 300))
            write_json(state_path, state)


def tick(config_path):
    config = load_config(config_path)
    if time.time() >= config['deadline']:
        return
    for job in config['jobs']:
        state_path, lock_path = paths(config, job)
        if not eligible(config, job, previous(state_path)):
            continue
        with lock_path.open('a+') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'run',
                          str(config_path.resolve()), job['name']], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['tick', 'run', 'status'])
    parser.add_argument('config', type=Path)
    parser.add_argument('name', nargs='?')
    args = parser.parse_args()
    if args.action == 'tick':
        tick(args.config)
    elif args.action == 'run':
        run_job(args.config, args.name)
    else:
        config = load_config(args.config)
        print(json.dumps({j['name']: previous(paths(config, j)[0]) for j in config['jobs']}, indent=2))


if __name__ == '__main__':
    main()
