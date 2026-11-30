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
import re
from pathlib import Path
import signal
import ssl
import subprocess
import sys
import threading
import time
import urllib.error

_local = threading.local()
_transport_probe = None
_command_environment = None


def configure_transport(*, probe=None, command_env=None):
    """Install process-local, verified transport callbacks; no system changes."""
    global _transport_probe, _command_environment
    if probe is not None and not callable(probe):
        raise TypeError('probe must be callable')
    if command_env is not None and not callable(command_env):
        raise TypeError('command_env must be callable')
    _transport_probe, _command_environment = probe, command_env


def command_environment():
    result = _command_environment() if _command_environment else os.environ.copy()
    if not isinstance(result, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in result.items()):
        raise TypeError('command transport callback must return a string environment')
    return result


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


def unavailable(metrics, *, include_load=True):
    if not metrics['ready']:
        return 'proxy health is unready'
    if include_load and metrics['load_1m'] > float(os.environ.get('FG_NET_GUARD_MAX_LOAD', '16')):
        return 'host load is high'
    if metrics.get('headroom') is None or metrics['headroom'] < 256:
        return 'proxy descriptor headroom is low'
    if metrics.get('rss_bytes') is None or metrics['rss_bytes'] > 768 * 1024 * 1024:
        return 'proxy resident memory is high'
    return None


def pre_source_attestation_failure(error):
    if error is None:
        return False
    try:
        from bounded_http import AttestationUnavailable
    except ImportError:
        return False
    return isinstance(error, AttestationUnavailable)


def pre_source_deadline(error):
    """Recognize only typed local budget failures known to precede source I/O."""
    if error is None:
        return False
    try:
        from bounded_http import AcquisitionDeadline
    except ImportError:
        return False
    pending, seen = [error], set()
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, AcquisitionDeadline):
            return True
        for nested in (getattr(item, '__cause__', None), getattr(item, 'reason', None)):
            if isinstance(nested, BaseException):
                pending.append(nested)
    return False


def transport_failure(error):
    if pre_source_deadline(error):
        return False
    pending, seen = [error], set()
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, ssl.SSLCertVerificationError):
            return False
        for nested in (getattr(item, '__cause__', None), getattr(item, 'reason', None)):
            if isinstance(nested, BaseException):
                pending.append(nested)
    if isinstance(error, urllib.error.HTTPError):
        return False
    return isinstance(error, (TimeoutError, ConnectionError, urllib.error.URLError)) or any(
        term in str(error).lower() for term in ('tls handshake', 'timed out', 'econnreset', 'broken pipe',
                                               'connection reset', 'failed to connect', 'unexpected eof'))


def small_allowed(url, root=None):
    if url == 'https://am.i.mullvad.net/json':
        return True
    try:
        return url in json.loads(((root or state_dir()) / 'allowed-small.json').read_text()).get('urls', [])
    except (FileNotFoundError, json.JSONDecodeError):
        return False


def check_deadline():
    deadline = float(os.environ.get('FG_NET_GUARD_DEADLINE', '0'))
    if deadline and time.time() >= deadline:
        raise TimeoutError('Overnight network deadline reached')


def request_spacing():
    try:return max(0.1,min(1.0,float(os.environ.get('FG_NET_GUARD_SPACING','1'))))
    except ValueError:return 1.0


@contextmanager
def request(label='collector', probe=None, *, _small_url=None, _transfer_bytes=None):
    if _transfer_bytes is not None and (type(_transfer_bytes) is not int or not 0 <= _transfer_bytes <= 8 * 1024 * 1024):
        raise ValueError('bounded transfer requires a known size of at most 8 MiB')
    if _small_url and _transfer_bytes is not None:
        raise ValueError('choose a source capture or a bounded transfer')
    attestation = (_small_url == 'https://am.i.mullvad.net/json' and
                   label in ('fixed-exit-check', 'vpn-direct-attestation'))
    if getattr(_local, 'depth', 0):
        yield {}
        return
    root = state_dir()
    probe = probe or _transport_probe or health
    if _small_url and not small_allowed(_small_url, root):
        raise PermissionError('Small request URL is not registered')
    warned = None
    while True:
        check_deadline()
        lock = (root / 'outbound.lock').open('a+')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            time.sleep(0.5)
            continue
        try:
            check_deadline()
            state = load_state(root)
            metrics = probe()
            bounded = bool(_small_url) or _transfer_bytes is not None
            data_paced = bounded and not attestation
            reason = 'manually paused' if state.get('paused') else unavailable(metrics, include_load=not bounded)
            if _transfer_bytes is not None and state.get('transfer_paused'):
                reason = 'bounded transfers suspended: ' + state.get('transfer_pause_reason', '')
            wait = max(0, state.get('cooldown_until', 0) - time.time())
            if attestation:
                proof_wait = max(0, state.get('attestation_cooldown_until', 0)-time.time())
                if proof_wait > wait:
                    wait = proof_wait
                    reason = reason or 'fixed-exit proof cooldown'
            if data_paced and metrics['load_1m'] > float(os.environ.get('FG_NET_GUARD_MAX_LOAD', '16')):
                pacing = max(0, state.get('small_started_at', 0) + 60 - time.time())
                if pacing > wait:
                    wait = pacing
                    reason = reason or 'bounded source pacing'
            if _transfer_bytes:
                pacing = max(0, state.get('transfer_started_at', 0) + 120 - time.time())
                if pacing > wait:
                    wait = pacing
                    reason = reason or 'reserved source collection minute'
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
        spacing = request_spacing() - (time.time() - state.get('finished_at', 0))
        if spacing > 0:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
            time.sleep(spacing)
            continue
        previous_small_started_at = state.get('small_started_at', 0)
        state.update(holder={'pid': os.getpid(), 'label': label, 'started_at': time.time()},
                     last_health=metrics, waiting_reason=None)
        if data_paced:
            state['small_started_at'] = time.time()
        if _transfer_bytes:
            state['transfer_started_at'] = time.time()
        save_state(root, state)
        break
    ticket = {'bytes': _transfer_bytes or 0}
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
        # A proof rejection or local budget expiry before HTTP used no data slot.
        # Keep actual source errors, zero-body successes and transfers paced.
        if (data_paced and ticket.get('bytes', 0) == 0
                and (pre_source_attestation_failure(error) or pre_source_deadline(error))):
            state['small_started_at'] = previous_small_started_at
        if attestation and error:
            state.update(attestation_cooldown_until=time.time()+60,
                         attestation_error=type(error).__name__+': '+str(error)[:180])
        elif attestation and ticket.get('bytes', 0):
            state.update(attestation_cooldown_until=0, attestation_error=None)
        if _transfer_bytes is not None:
            try:
                post = probe()
                failure = unavailable(post, include_load=False)
            except Exception as health_error:
                post = {'ready': False, 'health_error': type(health_error).__name__}
                failure = 'post-transfer health unavailable'
            if error and (isinstance(error, (TimeoutError, subprocess.TimeoutExpired)) or re.search(r'\b408\b|timed out', str(error), re.I)):
                failure = type(error).__name__ + ': ' + str(error)[:200]
            if failure:
                state.update(transfer_paused=True, transfer_pause_reason=failure)
            state['transfer_last_health'] = post
        if error and transport_failure(error):
            state['transport_failures'] = state.get('transport_failures', 0) + 1
            if state['transport_failures'] >= 2:
                state['cooldown_until'] = time.time() + 300
        elif ((error is None and not (attestation and not ticket.get('bytes', 0)))
              or isinstance(error, urllib.error.HTTPError)):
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
        try:
            from bounded_http import ensure_attestation, require_fresh_attestation
        except ImportError:
            ensure_attestation = require_fresh_attestation = None
        if ensure_attestation:
            ensure_attestation()
        with request('source-fetch') as ticket:
            if require_fresh_attestation:
                require_fresh_attestation()
            body = original(self, url, *args, **kwargs)
            ticket['bytes'] = len(body)
            return body
    get._field_guide_network_guarded = True
    get._fg_unwrapped = original
    fetcher_class.get = get


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status', 'pause', 'resume', 'run', 'allow-small'])
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.action == 'allow-small':
        from urllib.parse import urlsplit
        root = state_dir()
        with (root / 'outbound.lock').open('a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = root / 'allowed-small.json'
            urls = set(json.loads(path.read_text()).get('urls', [])) if path.exists() else set()
            for url in args.command:
                parsed = urlsplit(url)
                if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
                    parser.error('small sources require an exact public HTTPS URL without credentials')
                urls.add(url)
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps({'urls': sorted(urls)}, indent=2) + '\n')
            os.replace(temporary, path)
        print(json.dumps({'registered_small_sources': len(urls)}))
        return
    if args.action == 'run':
        command = args.command[1:] if args.command[:1] == ['--'] else args.command
        if not command:
            parser.error('run requires a command')
        with request('command'):
            process = subprocess.Popen(command, text=True, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, start_new_session=True, env=command_environment())
            previous = {}
            def cancelled(signum, frame):
                raise SystemExit(128 + signum)
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous[signum] = signal.signal(signum, cancelled)
            try:
                stdout, stderr = process.communicate(timeout=float(os.environ.get('FG_NET_GUARD_COMMAND_TIMEOUT', '180')))
                sys.stdout.write(stdout)
                sys.stderr.write(stderr)
                if process.returncode and transport_failure(RuntimeError(stderr)):
                    raise ConnectionError(stderr[-400:])
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                for signum, handler in previous.items():
                    signal.signal(signum, handler)
        raise SystemExit(process.returncode)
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
