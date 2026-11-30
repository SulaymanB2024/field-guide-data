#!/usr/bin/env python3
"""One shared outbound lane, with local proxy health and recoverable backoff.

Set FG_NET_GUARD_STATE to a shared local directory. This never changes proxy,
VPN, system limits or other collectors. Use request() around complete fetches,
guard_fetcher() with the existing AdaptiveFetcher, or the run CLI for commands.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.error

_local = threading.local()


def state_dir():
    path = Path(os.environ.get('FG_NET_GUARD_STATE', Path(__file__).resolve().parents[1] / '.build/network-guard'))
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_state(root):
    try:
        return json.loads((root / 'state.json').read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(root, state):
    temp = root / f'state.{os.getpid()}.tmp'
    temp.write_text(json.dumps(state, indent=2) + '\n')
    os.replace(temp, root / 'state.json')


def health():
    helper = Path(os.environ.get('FG_EGRESS_HELPER_DIR', Path.home() / 'Projects/egress-guard'))
    sys.path.insert(0, str(helper))
    try:
        import status
        result = status.health(17982, include_unready=True)
    except Exception:
        result = {'ready': False}
    finally:
        sys.path.remove(str(helper))
    pid = result.get('pid')
    rss = None
    if isinstance(pid, int):
        try:
            proc = subprocess.run(['ps', '-p', str(pid), '-o', 'rss='], text=True, capture_output=True, timeout=3)
            rss = int(proc.stdout.strip()) * 1024
        except (ValueError, subprocess.TimeoutExpired):
            pass
    return {'ready': result.get('ready') is True, 'pid': pid,
            'headroom': result.get('descriptor_capacity', {}).get('headroom'),
            'rss_bytes': rss, 'load_1m': os.getloadavg()[0]}


def unavailable(metrics):
    if not metrics['ready']:
        return 'proxy health is unready'
    if metrics['load_1m'] > float(os.environ.get('FG_NET_GUARD_MAX_LOAD', '16')):
        return 'host load is high'
    if metrics.get('headroom') is not None and metrics['headroom'] < 256:
        return 'proxy descriptor headroom is low'
    if metrics.get('rss_bytes') is not None and metrics['rss_bytes'] > 768 * 1024 * 1024:
        return 'proxy resident memory is high'
    return None


def transport_failure(error):
    if isinstance(error, urllib.error.HTTPError):
        return False
    return isinstance(error, (TimeoutError, ConnectionError, urllib.error.URLError)) or any(
        term in str(error).lower() for term in ('tls handshake', 'timed out', 'econnreset', 'broken pipe',
                                               'connection reset', 'failed to connect', 'unexpected eof'))


@contextmanager
def request(label='collector', probe=health):
    if getattr(_local, 'depth', 0):
        yield {}
        return
    root = state_dir()
    warned = None
    while True:
        deadline = float(os.environ.get('FG_NET_GUARD_DEADLINE', '0'))
        if deadline and time.time() >= deadline:
            raise TimeoutError('Overnight network deadline reached')
        lock = (root / 'outbound.lock').open('a+')
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            state = load_state(root)
            metrics = probe()
            reason = 'manually paused' if state.get('paused') else unavailable(metrics)
            wait = max(0, state.get('cooldown_until', 0) - time.time())
        except BaseException:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
            raise
        if wait:
            reason = reason or 'transport cooldown'
        if reason:
            state.update(last_health=metrics, waiting_reason=reason, updated_at=time.time())
            save_state(root, state)
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
            if reason != warned:
                print(json.dumps({'network_guard': 'waiting', 'reason': reason, 'label': label}), flush=True)
                warned = reason
            time.sleep(min(15, wait) if wait > 0 else 15)
            continue
        spacing = 1.0 - (time.time() - state.get('finished_at', 0))
        if spacing > 0:
            time.sleep(spacing)
        state.update(holder={'pid': os.getpid(), 'label': label, 'started_at': time.time()},
                     last_health=metrics, waiting_reason=None)
        save_state(root, state)
        break
    ticket = {}
    _local.depth = 1
    error = None
    try:
        yield ticket
    except BaseException as exc:
        error = exc
        raise
    finally:
        _local.depth = 0
        state = load_state(root)
        if error and transport_failure(error):
            state['transport_failures'] = state.get('transport_failures', 0) + 1
            if state['transport_failures'] >= 2:
                state['cooldown_until'] = time.time() + 300
        elif error is None or isinstance(error, urllib.error.HTTPError):
            state['transport_failures'] = 0
        state.update(holder=None, finished_at=time.time(), attempts=state.get('attempts', 0) + 1,
                     captured_bytes=state.get('captured_bytes', 0) + ticket.get('bytes', 0),
                     last_error=str(error)[:250] if error else None)
        try:
            save_state(root, state)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()


def guard_fetcher(fetcher_class):
    if getattr(fetcher_class.get, '_field_guide_network_guarded', False):
        return
    original = fetcher_class.get

    def get(self, url, *args, **kwargs):
        kwargs['retries'] = 1
        with request('source-fetch') as ticket:
            body = original(self, url, *args, **kwargs)
            ticket['bytes'] = len(body)
            return body
    get._field_guide_network_guarded = True
    fetcher_class.get = get


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status', 'pause', 'resume', 'run'])
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.action == 'run':
        command = args.command[1:] if args.command[:1] == ['--'] else args.command
        if not command:
            parser.error('run requires a command')
        with request('command'):
            result = subprocess.run(command, text=True, capture_output=True)
            sys.stdout.write(result.stdout)
            sys.stderr.write(result.stderr)
            if result.returncode and transport_failure(RuntimeError(result.stderr)):
                raise ConnectionError(result.stderr[-400:])
        raise SystemExit(result.returncode)
    root = state_dir()
    with (root / 'outbound.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load_state(root)
        if args.action in ['pause', 'resume']:
            state['paused'] = args.action == 'pause'
            save_state(root, state)
    print(json.dumps({'state': state, 'health': health()}))


if __name__ == '__main__':
    main()
