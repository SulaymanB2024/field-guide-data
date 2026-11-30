"""Offline tests. The only listening socket is a synthetic loopback CONNECT stall."""
from contextlib import contextmanager
import gzip
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

import bounded_http as b

URL = 'https://source.example/public'


class FakeSocket:
    def __init__(self, raw):
        self.raw = io.BytesIO(raw)

    def makefile(self, mode, buffering=0):
        return self.raw


def parse(raw, method='GET', cap=512 * 1024):
    sock = b._LimitedSocket(FakeSocket(raw), [cap])
    with http.client.HTTPResponse(sock, method=method) as response:
        response.begin()
        return b._read_response(response, URL, method, time.monotonic() + 10, cap)


def message(body, headers=b'', status=b'200 OK'):
    return b'HTTP/1.1 ' + status + b'\r\nContent-Type: application/json\r\n' + headers + b'\r\n' + body


class ResponseTests(unittest.TestCase):
    def test_public_modal_header_validation(self):
        expected = {'X-Requested-With': 'XMLHttpRequest', 'Referer': URL + '?plan=12'}
        self.assertEqual(b.validate_source_headers(URL, expected), expected)
        for headers in ({'Authorization': 'x'}, {'Cookie': 'x'}, {'Referer': 'https://other.example/a'},
                        {'Referer': 'https://a:b@source.example/'}, {'Referer': 'http://source.example/'},
                        {'X-Requested-With': 'other'}, {'Referer': URL + '\r\nx-test: x'},
                        {'Referer': URL, 'referer': URL}):
            with self.subTest(headers=headers), self.assertRaises(ValueError):
                b.validate_source_headers(URL, headers)

    def test_public_script_and_plain_text_retained_without_execution(self):
        body = b'window.promo = {"offer": "one month free"}; throw new Error("do not execute");'
        for kind in (b'text/plain', b'text/javascript', b'application/javascript', b'application/x-javascript'):
            with self.subTest(kind=kind):
                response = b'HTTP/1.1 200 OK\r\nContent-Type: ' + kind + b'\r\nContent-Length: ' + str(len(body)).encode() + b'\r\n\r\n' + body
                captured = parse(response)
                self.assertTrue(captured.complete)
                self.assertEqual(captured.body, body)

    def test_chunked_gzip_retains_encoded_bytes_hashes_and_duplicate_headers(self):
        wire = gzip.compress(b'a' * 12_000)
        framing = hex(len(wire))[2:].encode() + b';ext=a\r\n' + wire + b'\r\n0\r\n\r\n'
        capture = parse(message(framing, b'Content-Encoding: gzip\r\nTransfer-Encoding: chunked\r\nX-T: a\r\nX-T: b\r\n'))
        self.assertTrue(capture.complete)
        self.assertEqual(capture.raw_wire, wire)
        self.assertEqual(capture.body, b'a' * 12_000)
        self.assertEqual(capture.raw_sha256, hashlib.sha256(wire).hexdigest())
        self.assertEqual(capture.body_sha256, hashlib.sha256(capture.body).hexdigest())
        self.assertEqual(capture.headers[-2:], (('X-T', 'a'), ('X-T', 'b')))

    def test_gzip_bomb_capped(self):
        wire = gzip.compress(b'a' * 2_000_000)
        capture = parse(message(wire, b'Content-Encoding: gzip\r\n'), cap=4096)
        self.assertEqual((capture.reason, len(capture.body)), ('decoded_limit', 4096))
        self.assertTrue(capture.truncated)
        self.assertFalse(capture.complete)

    def test_wire_cap_includes_framing_and_keeps_prefix(self):
        capture = parse(message(b'abcde' * 60, b'Content-Length: 300\r\n'), cap=160)
        self.assertEqual(capture.reason, 'wire_limit')
        self.assertGreater(len(capture.raw_wire), 0)
        self.assertLess(len(capture.raw_wire), 160)
        self.assertEqual(capture.raw_wire, capture.body)

    def test_truncated_framing_is_not_complete(self):
        for headers, data in [(b'Content-Length: 10\r\n', b'abc'),
                              (b'Transfer-Encoding: chunked\r\n', b'4\r\nab')]:
            with self.subTest(headers=headers):
                capture = parse(message(data, headers))
                self.assertEqual(capture.reason, 'incomplete_transfer')
                self.assertTrue(capture.truncated)
                self.assertEqual(capture.raw_wire, data[-2:] if 'chunked' in headers.decode() else data)

    def test_redirect_not_opened_or_read(self):
        capture = parse(message(b'a' * 400, b'Location: https://offsite.example/foo\r\n', b'302 Found'))
        self.assertEqual(capture.reason, 'redirect')
        self.assertEqual(capture.body, b'')
        self.assertEqual(dict(capture.headers)['Location'], 'https://offsite.example/foo')
        self.assertEqual(capture.final_url, URL)

    def test_head_keeps_headers(self):
        c = parse(message(b'', b'Content-Length: 999999\r\n'), method='HEAD')
        self.assertTrue(c.complete)
        self.assertEqual(c.body, b'')

    def test_unsupported_type_and_encoding_keep_headers(self):
        c = parse(b'HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n\r\nABC')
        self.assertEqual(c.reason, 'unsupported_content_type')
        self.assertEqual(c.raw_wire, b'')
        c = parse(message(b'data', b'Content-Encoding: br\r\n'))
        self.assertEqual(c.reason, 'unsupported_encoding')
        self.assertEqual(c.encoding, 'br')

    def test_image_and_pdf_bytes_retained_without_decoding(self):
        for media, body in [(b'image/jpeg',b'\xff\xd8original\xff\xd9'),
                            (b'application/pdf',b'%PDF-1.7\noriginal bytes')]:
            with self.subTest(media=media):
                captured = parse(b'HTTP/1.1 200 OK\r\nContent-Type: '+media+b'\r\nContent-Length: '+str(len(body)).encode()+b'\r\n\r\n'+body)
                self.assertTrue(captured.complete)
                self.assertEqual(captured.body,body)
                self.assertEqual(captured.raw_wire,body)

    def test_incomplete_and_invalid_gzip(self):
        for data, reason in [(gzip.compress(b'abc')[:-1], 'incomplete_gzip'), (b'not a gzip', 'invalid_gzip')]:
            self.assertEqual(parse(message(data, b'Content-Encoding: gzip\r\n')).reason, reason)

    def test_verified_local_tls_get_through_connect(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as work, socket.socket() as listener:
            work = Path(work)
            key, cert, config = (work / name for name in ('key', 'cert', 'config'))
            config.write_text('[req]\ndistinguished_name=dn\nx509_extensions=ext\n[dn]\n[ext]\n'
                              'subjectAltName=DNS:source.example\nbasicConstraints=critical,CA:TRUE\n')
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                            '-subj', '/CN=source.example', '-config', str(config), '-keyout', str(key),
                            '-out', str(cert)], check=True, capture_output=True)
            server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_tls.load_cert_chain(cert, key)
            client_tls = ssl.create_default_context(cafile=cert)
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            requests = []

            def headers_from(sock):
                data = bytearray()
                while b'\r\n\r\n' not in data:
                    chunk = sock.recv(1024)
                    if not chunk:
                        break
                    data.extend(chunk)
                return bytes(data)

            def serve():
                with listener.accept()[0] as peer:
                    peer.settimeout(2)
                    requests.append(headers_from(peer))
                    peer.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
                    with server_tls.wrap_socket(peer, server_side=True) as channel:
                        requests.append(headers_from(channel))
                        channel.sendall(message(b'{}', b'Content-Length: 2\r\n'))

            server = threading.Thread(target=serve, daemon=True)
            server.start()
            with patch.object(b, 'PROXY', listener.getsockname()), patch.object(b.ssl, 'create_default_context', return_value=client_tls):
                result = b._transaction(URL, 'GET', b.LIMIT, headers={
                    'X-Requested-With': 'XMLHttpRequest', 'Referer': 'https://source.example/source-page'})
            server.join(2)
            self.assertEqual(result.body, b'{}')
            self.assertTrue(result.complete)
            self.assertIn(b'CONNECT source.example:443', requests[0])
            self.assertIn(b'GET /public HTTP/1.1', requests[1])
            self.assertIn(b'Host: source.example', requests[1])
            self.assertIn(b'X-Requested-With: XMLHttpRequest', requests[1])
            self.assertIn(b'Referer: https://source.example/source-page', requests[1])

    def test_stalled_connect_is_cancelled_and_closed(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            listener.settimeout(1)
            requests = []
            closed = threading.Event()

            def never_send_headers():
                with listener.accept()[0] as peer:
                    peer.settimeout(1)
                    requests.append(peer.recv(2048))
                    while peer.recv(1024):
                        pass
                    closed.set()

            server = threading.Thread(target=never_send_headers, daemon=True)
            server.start()
            started = time.monotonic()
            with patch.object(b, 'PROXY', listener.getsockname()), patch.object(b, 'SECONDS', 0.25):
                with self.assertRaises(TimeoutError):
                    b._transaction(URL, 'GET', b.LIMIT)
            self.assertLess(time.monotonic() - started, 1.0)
            self.assertTrue(closed.wait(1))
            server.join(1)
            self.assertIn(b'CONNECT source.example:443', requests[0])


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(directory.cleanup)
        self.ok = Path(directory.name) / '.proxy-ok'
        self.calls = []

        @contextmanager
        def request(label, _small_url):
            self.calls.append(_small_url)
            yield {}

        self.adaptive = types.SimpleNamespace(LOGIN_HOST=re.compile(r'^login\.'), LOGIN_PATH=re.compile('/login'),
                                              CHALLENGE=re.compile(b'captcha'))
        modules = {'fg_proxy': types.SimpleNamespace(OK=self.ok, MAX_AGE=300),
                   'network_guard': types.SimpleNamespace(request=request, state_dir=lambda: self.ok.parent), 'adaptive': self.adaptive}
        self.enterContext(patch.dict(sys.modules, modules))
        self.enterContext(patch.dict(os.environ, {'FG_NET_GUARD_DEADLINE': '0'}))

    def fresh(self):
        self.ok.touch()
        b._route_stamp().write_text(json.dumps(b._file_identity(self.ok.stat())))

    def proof(self, raw=b'{"mullvad_exit_ip":true,"ip":"192.0.2.1","mullvad_exit_ip_hostname":"fixture"}'):
        return parse(message(raw))

    def test_stale_proof_gets_separate_lease_then_source(self):
        with patch.object(b, '_transaction', side_effect=[self.proof(), parse(message(b'{}'))]) as transaction:
            capture = b.fetch(URL)
        self.assertTrue(capture.complete)
        self.assertEqual(self.calls, [b.ATTEST_URL, URL])
        self.assertEqual(transaction.call_args_list[0].args[:2], (b.ATTEST_URL, 'GET'))
        self.assertEqual(json.loads(self.ok.read_text())['exit'], 'fixture')

    def test_stale_or_wrong_attestation_fails_closed(self):
        for body in [b'{"mullvad_exit_ip":false}', b'[]', b'oops']:
            with self.subTest(body=body), patch.object(b, '_transaction', return_value=self.proof(body)):
                self.calls.clear()
                with self.assertRaises(b.AttestationUnavailable):
                    b.fetch(URL)
                self.assertEqual(self.calls, [b.ATTEST_URL])
                self.assertFalse(self.ok.exists())

    def test_busy_check_lock_releases_without_fetch(self):
        with Path(str(self.ok) + '.lock').open('a+') as other, patch.object(b, '_transaction') as transaction:
            b.fcntl.flock(other, b.fcntl.LOCK_EX)
            with self.assertRaises(b.AttestationUnavailable):
                b.fetch(URL)
            transaction.assert_not_called()

    def test_ambient_proof_alone_cannot_admit_a_source(self):
        self.ok.touch()
        with patch.object(b, '_transaction', return_value=self.proof(b'{"mullvad_exit_ip":false}')):
            with self.assertRaises(b.AttestationUnavailable):
                b.fetch(URL)
        self.assertEqual(self.calls, [b.ATTEST_URL])

    def test_incomplete_transfer_is_charged_and_prefix_returned(self):
        self.fresh()
        errors = []

        @contextmanager
        def guard(label, _small_url):
            ticket = {}
            try:
                yield ticket
            except ConnectionError as exc:
                errors.append((str(exc), ticket))
                raise

        short = parse(message(b'foo', b'Content-Length: 8\r\n'))
        with patch.object(sys.modules['network_guard'], 'request', guard), patch.object(b, '_transaction', return_value=short):
            capture = b.fetch(URL)
        self.assertEqual(capture.raw_wire, b'foo')
        self.assertEqual(errors, [('incomplete_transfer', {'bytes': 3})])

    def test_expired_proof_at_source_admission_refuses(self):
        self.fresh()

        @contextmanager
        def wait_until_stale(label, _small_url):
            os.utime(self.ok, (1, 1))
            yield {}

        with patch.object(sys.modules['network_guard'], 'request', wait_until_stale), \
                patch.object(b, 'ensure_attestation', side_effect=self.fresh) as proof, \
                patch.object(b, '_transaction') as transport:
            with self.assertRaises(b.AttestationUnavailable):
                b.fetch(URL)
            self.assertEqual(proof.call_count, 2)
            transport.assert_not_called()

    def test_queued_proof_expiry_renews_once_before_one_source_request(self):
        self.fresh()
        first = True

        @contextmanager
        def queued(label, _small_url):
            nonlocal first
            self.calls.append(_small_url)
            if _small_url == URL and first:
                first = False
                os.utime(self.ok, (1, 1))
            yield {}

        with patch.object(sys.modules['network_guard'], 'request', queued), \
                patch.object(b, '_transaction', side_effect=[self.proof(), parse(message(b'{}'))]) as transport:
            capture = b.fetch(URL)
        self.assertTrue(capture.complete)
        self.assertEqual(self.calls, [URL, b.ATTEST_URL, URL])
        self.assertEqual([call.args[0] for call in transport.call_args_list], [b.ATTEST_URL, URL])

    def test_http_refusal_is_not_retried_by_proof_recovery(self):
        self.fresh()
        refusal = parse(message(b'Forbidden', status=b'403 Forbidden'))
        with patch.object(b, '_transaction', return_value=refusal) as transport:
            capture = b.fetch(URL)
        self.assertEqual(capture.status, 403)
        self.assertEqual(self.calls, [URL])
        self.assertEqual(transport.call_count, 1)

    def test_refusals_and_challenge(self):
        for url, method in [(URL, 'POST'), ('http://x.test', 'GET'), ('https://x.test/login', 'GET'),
                            ('https://ratemyprofessors.com/', 'HEAD'), ('https://user@x.test/p', 'GET')]:
            with self.subTest(url=url), self.assertRaises((ValueError, PermissionError)):
                b.fetch(url, method)
        self.assertFalse(self.calls)
        self.fresh()
        with patch.object(b, '_transaction', return_value=parse(message(b'captcha'))):
            self.assertEqual(b.fetch(URL).reason, 'challenge')
        self.assertEqual(self.calls, [URL])


if __name__ == '__main__':
    unittest.main()
