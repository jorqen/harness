"""Wire contract on real curl and loopback HTTP, without browsers or real credentials."""
import base64
import http.server
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import time
from types import SimpleNamespace

SCRIPT = Path(__file__).resolve().parents[2] / 'skills/browser-session/scripts/http_get.py'
sys.path.insert(0, str(SCRIPT.parent))
import read_json

KEYS = {'status', 'url', 'body', 'body_encoding', 'auth_required'}


class BrowserResponseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                cls.seen.append(self.path)
                status, body = 200, 'Полный текст\n'.encode()
                if self.path == '/binary':
                    body = b'\x00\xffbinary'
                elif self.path == '/large':
                    body = ('строка\n' * 100000).encode()
                elif self.path.startswith('/status/'):
                    status = int(self.path.rsplit('/', 1)[-1]); body = b'private-login-secret'
                elif self.path == '/redirect':
                    status, body = 302, b'private-login-secret'
                self.send_response(status)
                self.send_header('Set-Cookie', 'private-header-secret')
                if status == 302:
                    self.send_header('Location', '/unexpected?token=secret')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join(5)

    def call(self, path='/', extra=()):
        url = f'http://127.0.0.1:{self.server.server_port}{path}'
        result = subprocess.run([sys.executable, str(SCRIPT), '--url', url, *extra], capture_output=True, timeout=10)
        data = json.loads(result.stdout)
        self.assertEqual(set(data), KEYS)
        self.assertNotIn(b'private-header-secret', result.stdout + result.stderr)
        return result, data, url

    def test_full_text_and_binary_have_lossless_body(self):
        for path, expected in (('/', 'Полный текст\n'.encode()), ('/binary', b'\x00\xffbinary')):
            with self.subTest(path=path):
                result, data, url = self.call(path)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(data['status'], 200)
                self.assertEqual(data['url'], url)
                raw = base64.b64decode(data['body'], validate=True) if data['body_encoding'] == 'base64' else data['body'].encode()
                self.assertEqual(raw, expected)

    def test_large_body_is_not_a_truncated_preview(self):
        result, data, _ = self.call('/large')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(data['body'], 'строка\n' * 100000)

    def test_http_error_is_not_hidden_by_process_success(self):
        for status in (403, 404, 429, 500):
            with self.subTest(status=status):
                result, data, _ = self.call(f'/status/{status}')
                self.assertEqual(result.returncode, 0)
                self.assertEqual(data['status'], status)
                self.assertFalse(data['auth_required'])
                if status == 403:
                    self.assertEqual(data['body'], '')

    def test_authentication_is_distinct_and_does_not_expose_login_page(self):
        result, data, _ = self.call('/status/401')
        self.assertEqual(result.returncode, 3)
        self.assertTrue(data['auth_required'])
        self.assertEqual(data['body'], '')
        self.assertNotIn(b'private-login-secret', result.stdout + result.stderr)

    def test_redirect_is_not_followed_or_exposed(self):
        before = len(self.seen)
        result, data, _ = self.call('/redirect')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(data['status'], 302)
        self.assertEqual(data['body'], '')
        self.assertEqual(self.seen[before:], ['/redirect'])
        self.assertNotIn(b'token=secret', result.stdout + result.stderr)

    def test_network_failure_has_no_phantom_http_status(self):
        result = subprocess.run([sys.executable, str(SCRIPT), '--url', 'http://127.0.0.1:1', '--timeout', '.5'],
                                capture_output=True, timeout=3)
        data = json.loads(result.stdout)
        self.assertEqual(result.returncode, 4)
        self.assertIsNone(data['status'])
        self.assertEqual(data['body'], '')

    def test_cookie_jar_is_read_only_and_cookie_values_are_not_diagnostics(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as directory:
            jar = Path(directory) / 'cookies=private.txt'
            original = '# Netscape HTTP Cookie File\n127.0.0.1\tFALSE\t/\tFALSE\t0\tsid\tsynthetic-cookie\n'
            jar.write_text(original)
            result, _, _ = self.call(extra=['--cookies', str(jar)])
            self.assertEqual(result.returncode, 0)
            self.assertEqual(jar.read_text(), original)
            self.assertNotIn(b'synthetic-cookie', result.stderr)

    def test_private_output_keeps_the_complete_envelope_out_of_context(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as directory:
            output = Path(directory) / 'response.json'
            url = f'http://127.0.0.1:{self.server.server_port}/large'
            result = subprocess.run([sys.executable, str(SCRIPT), '--url', url, '--output', str(output)],
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            receipt = json.loads(result.stdout)
            self.assertNotIn('body', receipt)
            self.assertTrue(receipt['output_updated'])
            self.assertEqual(json.loads(output.read_text())['body'], 'строка\n' * 100000)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)

    def test_output_cannot_replace_the_cookie_source(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as directory:
            jar = Path(directory) / 'cookies.txt'
            jar.write_text('# Netscape HTTP Cookie File\n')
            before = jar.read_bytes()
            url = f'http://127.0.0.1:{self.server.server_port}/'
            result = subprocess.run([sys.executable, str(SCRIPT), '--url', url, '--cookies', str(jar),
                                     '--output', str(jar)], capture_output=True, timeout=3)
            self.assertEqual(result.returncode, 4)
            self.assertEqual(jar.read_bytes(), before)

    def test_transport_status_zero_is_not_an_http_response(self):
        response = subprocess.CompletedProcess([], 0, b'\n000', b'')
        with mock.patch.object(read_json, 'run', return_value=response):
            with self.assertRaises(read_json.ReadError) as error:
                read_json.get_response(SimpleNamespace(url='http://localhost/', cookies=None),
                                       time.monotonic() + 1, True, {})
        self.assertEqual(str(error.exception), 'invalid_http_response')

    def test_invalid_url_does_not_echo_embedded_credentials(self):
        result = subprocess.run([sys.executable, str(SCRIPT), '--url', 'https://user:private-password@example.test'],
                                capture_output=True, timeout=3)
        data = json.loads(result.stdout)
        self.assertEqual(result.returncode, 4)
        self.assertIsNone(data['url'])
        self.assertNotIn(b'private-password', result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
