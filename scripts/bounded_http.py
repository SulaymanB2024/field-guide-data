"""Small allowlisted GET/HEAD captures over the fixed local system proxy.

Each transaction, including a stale attestation refresh, takes its own admission.
raw_wire is the original encoded entity, excluding HTTP framing. Both entity
hashes describe the retained bytes; only a complete GET represents a full body.
"""
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import fcntl
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit
import zlib

LIMIT = 512 * 1024
SECONDS = 10.0
PROXY = ('127.0.0.1', 17982)
ATTEST_URL = 'https://am.i.mullvad.net/json'
UA = 'FieldGuideDataBot/1.0 (public-data research)'


class AcquisitionDeadline(TimeoutError):
    """A local job budget expired before a source connection was attempted."""


@dataclass(frozen=True)
class Capture:
    original_url: str
    final_url: str
    method: str
    status: int
    headers: tuple
    captured_at: str
    encoding: str
    raw_wire: bytes
    body: bytes
    reason: str
    truncated: bool

    @property
    def complete(self):
        return self.reason == 'complete'

    @property
    def raw_sha256(self):
        return hashlib.sha256(self.raw_wire).hexdigest()

    @property
    def body_sha256(self):
        return hashlib.sha256(self.body).hexdigest()


class AttestationUnavailable(RuntimeError):
    pass


class _RetainedTransportFailure(ConnectionError):
    def __init__(self, capture):
        super().__init__(capture.reason)
        self.capture = capture


class _WireLimit(Exception):
    pass


class _LimitedReader(io.RawIOBase):
    def __init__(self, source, budget):
        self.source = source
        self.budget = budget

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.budget[0] <= 0:
            raise _WireLimit('HTTP wire budget exhausted')
        count = self.source.readinto(memoryview(buffer)[:self.budget[0]])
        self.budget[0] -= count
        return count

    def close(self):
        try:
            self.source.close()
        finally:
            super().close()


class _LimitedSocket:
    def __init__(self, sock, budget):
        self.sock = sock
        self.budget = budget

    def makefile(self, mode):
        reader = _LimitedReader(self.sock.makefile(mode, buffering=0), self.budget)
        return io.BufferedReader(reader)


def _read_response(response, url, method, deadline, limit):
    headers = tuple(response.getheaders())
    encoding = ','.join(response.headers.get_all('Content-Encoding', [])).strip().lower() or 'identity'
    content_type = response.headers.get_content_type().lower()
    raw = bytearray()
    decoded = bytearray()

    def result(reason, truncated=False):
        return Capture(url, url, method, response.status, headers,
                       datetime.now(timezone.utc).isoformat(timespec='seconds'), encoding,
                       bytes(raw), bytes(decoded), reason, truncated)

    if 300 <= response.status < 400:
        return result('redirect' if response.headers.get('Location') else 'http_status')
    if not 200 <= response.status < 300:
        return result('http_status')
    if content_type not in ('text/html', 'application/xhtml+xml', 'application/json',
                            'text/plain', 'text/javascript', 'application/javascript',
                            'application/x-javascript', 'application/pdf', 'image/jpeg',
                            'image/png', 'image/webp', 'image/avif', 'image/gif') and not (
            content_type.startswith('application/') and content_type.endswith('+json')):
        return result('unsupported_content_type')
    if encoding not in ('identity', 'gzip'):
        return result('unsupported_encoding')
    if method == 'HEAD':
        return result('complete')
    inflater = zlib.decompressobj(zlib.MAX_WBITS | 16) if encoding == 'gzip' else None
    try:
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError('bounded source read deadline')
            if response.length == 0:
                break
            if len(raw) >= limit:
                return result('wire_limit', True)
            if len(decoded) >= limit:
                return result('decoded_limit', True)
            chunk = response.read1(min(16 * 1024, limit - len(raw)))
            if not chunk:
                if response.length:
                    return result('incomplete_transfer', True)
                break
            raw.extend(chunk)
            if inflater is None:
                decoded.extend(chunk)
                continue
            decoded.extend(inflater.decompress(chunk, limit - len(decoded)))
            if inflater.unconsumed_tail or (len(decoded) == limit and not inflater.eof):
                return result('decoded_limit', True)
            if inflater.unused_data:
                return result('trailing_gzip_data', True)
    except TimeoutError:
        return result('timeout', True)
    except OSError:
        return result('transport_failure', True)
    except _WireLimit:
        return result('wire_limit', True)
    except http.client.IncompleteRead:
        return result('incomplete_transfer', True)
    except zlib.error:
        return result('invalid_gzip', True)
    if inflater is not None and not inflater.eof:
        return result('incomplete_gzip', True)
    if response.status == 206:
        return result('partial_content', True)
    return result('complete')


def _deadline():
    remaining = SECONDS
    end = float(os.environ.get('FG_NET_GUARD_DEADLINE', 0))
    if end:
        remaining = min(remaining, end - time.time())
    if remaining <= 0:
        raise AcquisitionDeadline('network acquisition deadline reached')
    return time.monotonic() + remaining


def validate_source_headers(url, headers=None):
    """Public modal hints or exact HTML negotiation; no credentials."""
    if headers is None:
        return {}
    if not isinstance(headers, dict):
        raise ValueError('source headers must be a dictionary')
    target = urlsplit(url)
    canonical, seen = {}, set()
    for key, value in headers.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError('source header strings required')
        name = key.lower()
        if name in seen or name not in ('x-requested-with', 'referer', 'accept'):
            raise ValueError('only distinct public AJAX hints and HTML Accept allowed')
        seen.add(name)
        if not value.isascii() or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError('invalid source header characters')
        if name == 'accept':
            if value != 'text/html':
                raise ValueError('explicit Accept must be exactly text/html')
            canonical['Accept'] = value
        elif name == 'x-requested-with':
            if value != 'XMLHttpRequest':
                raise ValueError('exact public XMLHttpRequest header required')
            canonical['X-Requested-With'] = value
        else:
            ref = urlsplit(value)
            if (ref.scheme != 'https' or not ref.hostname or ref.username is not None
                    or ref.password is not None or ref.fragment
                    or (ref.hostname.lower(), ref.port or 443) != (target.hostname.lower(), target.port or 443)):
                raise ValueError('same HTTPS origin Referer required')
            canonical['Referer'] = value
    return canonical


def _transaction(url, method, limit, headers=None):
    parts = urlsplit(url)
    deadline = _deadline()
    address = (parts.hostname, parts.port or 443)
    context = ssl.create_default_context()
    connection = http.client.HTTPSConnection(*PROXY, context=context, timeout=SECONDS)
    connection.set_tunnel(*address)
    wire_budget = [limit]
    connection.response_class = lambda sock, *args, **kw: http.client.HTTPResponse(
        _LimitedSocket(sock, wire_budget), *args, **kw)
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock, closing(sock.dup()) as cancel:
        def connect_proxy(_address, *_args, **_kw):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AcquisitionDeadline('bounded source connect deadline')
            sock.settimeout(remaining)
            sock.connect(PROXY)
            return sock

        def abort():
            try:
                cancel.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        connection._create_connection = connect_proxy
        timer = threading.Timer(max(0, deadline - time.monotonic()), abort)
        timer.daemon = True
        timer.start()
        try:
            target = parts.path or '/'
            if parts.query:
                target += '?' + parts.query
            request_headers = {'User-Agent': UA, 'Connection': 'close',
                               'Accept': 'application/json,text/html,application/xhtml+xml',
                               'Accept-Encoding': 'gzip, identity'}
            request_headers.update(validate_source_headers(url, headers))
            connection.request(method, target, headers=request_headers)
            with connection.getresponse() as response:
                capture = _read_response(response, url, method, deadline, limit)
            if time.monotonic() >= deadline:
                return replace(capture, reason='timeout', truncated=True)
            return capture
        except (ssl.SSLCertVerificationError, AcquisitionDeadline):
            raise
        except _WireLimit as exc:
            raise ValueError('HTTP headers exceed the wire budget') from exc
        except (OSError, http.client.HTTPException) as exc:
            if time.monotonic() >= deadline or isinstance(exc, TimeoutError):
                raise TimeoutError('bounded source transaction deadline') from exc
            raise ConnectionError(str(exc)) from exc
        finally:
            timer.cancel()
            connection.close()
            timer.join()


def _capture(url, method, limit, ticket, headers=None):
    capture = _transaction(url, method, limit, headers=headers) if headers else _transaction(url, method, limit)
    ticket['bytes'] = len(capture.raw_wire)
    if capture.reason in ('timeout', 'transport_failure', 'incomplete_transfer'):
        raise _RetainedTransportFailure(capture)
    return capture


def _route_stamp():
    from network_guard import state_dir
    return state_dir() / 'fixed-exit-route.json'


def _file_identity(stat):
    return [stat.st_dev, stat.st_ino, stat.st_mtime_ns]


def _fresh():
    import fg_proxy
    try:
        stat = fg_proxy.OK.stat()
        age = time.time() - stat.st_mtime
        return (0 <= age < fg_proxy.MAX_AGE and
                json.loads(_route_stamp().read_text()) == _file_identity(stat))
    except (FileNotFoundError, ValueError, UnicodeError):
        return False


def require_fresh_attestation():
    if not _fresh():
        raise AttestationUnavailable('fixed-exit attestation is stale')


def ensure_attestation():
    import fg_proxy
    from network_guard import request
    if _fresh():
        return
    with request('fixed-exit-check', _small_url=ATTEST_URL) as ticket:
        if _fresh():
            return
        with Path(str(fg_proxy.OK) + '.lock').open('a+') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise AttestationUnavailable('fixed-exit verification already in progress') from exc
            if _fresh():
                return
            capture = _capture(ATTEST_URL, 'GET', 16 * 1024, ticket)
            if not capture.complete or capture.status != 200:
                raise AttestationUnavailable('fixed-exit check incomplete: ' + capture.reason)
            try:
                proof = json.loads(capture.body)
            except (ValueError, UnicodeError) as exc:
                raise AttestationUnavailable('invalid fixed-exit response') from exc
            if not isinstance(proof, dict) or proof.get('mullvad_exit_ip') is not True:
                raise AttestationUnavailable('fixed-exit verification failed')
            record = {'ip': proof.get('ip'), 'exit': proof.get('mullvad_exit_ip_hostname'),
                      'country': proof.get('country'), 'checked_at': time.strftime('%Y-%m-%dT%H:%M:%S')}
            temp = Path(str(fg_proxy.OK) + '.tmp')
            temp.write_text(json.dumps(record))
            temp.replace(fg_proxy.OK)
            # Other legacy writers may verify through ambient proxy settings. Tie
            # our explicit-loopback proof to this specific shared cache version.
            stamp = _route_stamp()
            temp = stamp.with_suffix('.tmp')
            temp.write_text(json.dumps(_file_identity(fg_proxy.OK.stat())))
            temp.replace(stamp)


def fetch(url, method='GET', *, headers=None):
    from network_guard import request
    import adaptive
    parts = urlsplit(url)
    if (method not in ('GET', 'HEAD') or parts.scheme != 'https' or not parts.hostname or
            parts.port not in (None, 443) or parts.username is not None or parts.password is not None or
            parts.fragment or not url.isascii() or any(ord(char) < 33 or ord(char) == 127 for char in url)):
        raise ValueError('expected an exact public HTTPS GET/HEAD URL')
    if (parts.hostname.rstrip('.').endswith('ratemyprofessors.com') or
            adaptive.LOGIN_HOST.search(parts.hostname) or adaptive.LOGIN_PATH.search(parts.path)):
        raise PermissionError('restricted collection destination')
    extra_headers = validate_source_headers(url, headers)
    for admission in range(2):
        ensure_attestation()
        try:
            with request('small-source', _small_url=url) as ticket:
                require_fresh_attestation()
                capture = _capture(url, method, LIMIT, ticket, headers=extra_headers) if extra_headers else _capture(url, method, LIMIT, ticket)
            break
        except AttestationUnavailable:
            # A queued proof can expire before source admission. Refresh it once;
            # no source request has happened and source refusals never enter here.
            if admission:
                raise
        except _RetainedTransportFailure as exc:
            # The admission context counted the transport error and released the lease.
            return exc.capture
    if adaptive.CHALLENGE.search(capture.body[:200_000]):
        return replace(capture, reason='challenge')
    return capture
