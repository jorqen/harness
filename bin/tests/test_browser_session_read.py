"""Real curl/jq and local HTTP boundaries; no browser or genuine credentials."""
import http.server
import json
import os
import socket
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import urlsplit


SCRIPT = Path(__file__).resolve().parents[2] / "skills/browser-session/scripts/read_json.py"
SECRET = "synthetic-cookie-secret"


class ReadJsonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                path = urlsplit(self.path).path
                cls.requests.append((path, self.headers.get("Host"), self.headers.get("Cookie", "")))
                status, body = 200, json.dumps({"cookie": self.headers.get("Cookie", "")}).encode()
                if path == "/large":
                    body = json.dumps({"rows": [{"id": i, "value": i % 7} for i in range(20000)]}).encode()
                elif path == "/poll":
                    count = sum(request[0] == path for request in cls.requests)
                    body = json.dumps({"ready": count >= 3, "attempt": count}).encode()
                elif path == "/never":
                    body = b'{"ready":false,"private":"synthetic-body-secret"}'
                elif path == "/invalid":
                    body = b"<html>synthetic-body-secret</html>"
                elif path == "/slow":
                    time.sleep(0.25)
                    body = b'{"ready":true}'
                elif path == "/redirect":
                    status, body = 302, b"synthetic-body-secret"
                elif path.startswith("/status/"):
                    status, body = int(path.rsplit("/", 1)[1]), b"synthetic-body-secret"
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", f"http://localhost:{self.server.server_port}/leaked?secret=redirect-secret")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except BrokenPipeError:
                    pass

            def log_message(self, *args):
                pass

        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.output = self.directory / "result.json"
        self.jar = self.directory / "cookies=private.txt"
        self.jar.write_text("# Netscape HTTP Cookie File\n"
                            f"127.0.0.1\tFALSE\t/\tFALSE\t0\tsid\t{SECRET}\n"
                            "127.0.0.1\tFALSE\t/private\tFALSE\t0\tpath\tpath-secret\n"
                            "127.0.0.1\tFALSE\t/\tTRUE\t0\tsecure\tsecure-secret\n"
                            "example.invalid\tFALSE\t/\tFALSE\t0\tforeign\tforeign-secret\n")
        self.requests.clear()

    def read(self, path="/", *arguments, host="127.0.0.1", cookies=True):
        command = [sys.executable, str(SCRIPT), "--url",
                   f"http://{host}:{self.server.server_port}{path}", "--output", str(self.output)]
        if cookies:
            command += ["--cookies", str(self.jar)]
        return subprocess.run(command + list(arguments), capture_output=True, timeout=10)

    def error(self, result, code):
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        metadata = json.loads(result.stderr)
        self.assertEqual(metadata["error"], code)
        self.assertFalse(metadata["output_updated"])
        for secret in (SECRET, "synthetic-body-secret", "query-secret", "redirect-secret"):
            self.assertNotIn(secret.encode(), result.stderr)
        return metadata

    def test_complete_large_json_and_real_jq_filter_aggregate(self):
        result = self.read("/large", "--jq", "[.rows[] | select(.value == 3)] | {count:length,total:map(.id)|add}")
        self.assertEqual(result.returncode, 0, result.stderr)
        selected = json.loads(result.stdout)
        raw = self.output.read_bytes()
        document = json.loads(raw)
        self.assertGreater(len(raw), 500000)
        matching = [row["id"] for row in document["rows"] if row["value"] == 3]
        self.assertEqual(selected, {"count": len(matching), "total": sum(matching)})
        metadata = json.loads(result.stderr)
        self.assertEqual(metadata["bytes"], len(raw))
        self.assertEqual(metadata["attempts"], 1)
        self.assertEqual(metadata["hostname"], "127.0.0.1")
        self.assertEqual(metadata["status"], 200)
        self.assertEqual(metadata["output"], str(self.output))
        self.assertTrue(metadata["output_updated"])
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)

    def test_cookie_path_host_and_no_mutation_of_jar(self):
        original = self.jar.read_bytes()
        for path, expected in (("/", False), ("/private/a", True), ("/private-other", False)):
            result = self.read(path)
            self.assertEqual(result.returncode, 0, result.stderr)
            cookie = json.loads(self.output.read_bytes())["cookie"]
            self.assertIn(f"sid={SECRET}", cookie)
            self.assertEqual("path=path-secret" in cookie, expected)
            self.assertNotIn("foreign", cookie)
            self.assertEqual(json.loads(result.stdout), json.loads(result.stderr))
        result = self.read(host="localhost")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.output.read_bytes())["cookie"], "")
        self.assertEqual(self.jar.read_bytes(), original)

    def test_secure_and_host_only_scope_of_real_curl_cookie_reader(self):
        # Use an ordinary hostname to exercise Secure scope without curl's
        # deliberate localhost secure-context exception. No external DNS/network.
        self.jar.write_text("# Netscape HTTP Cookie File\n"
                            ".scope.example\tFALSE\t/\tFALSE\t0\thostonly\thost-secret\n"
                            ".scope.example\tTRUE\t/\tFALSE\t0\tdomain\tdomain-secret\n"
                            ".scope.example\tTRUE\t/\tTRUE\t0\tsecure\tsecure-secret\n")
        for host, expected in (("scope.example", "hostonly=host-secret"),
                               ("sub.scope.example", "domain=domain-secret")):
            result = subprocess.run([
                "curl", "--disable", "--silent", "--show-error", "--noproxy", "*",
                "--max-time", "3", "--cookie", "-", "--resolve",
                f"{host}:{self.server.server_port}:127.0.0.1",
                f"http://{host}:{self.server.server_port}/",
            ], input=self.jar.read_bytes(), capture_output=True, timeout=5, check=True)
            cookie = json.loads(result.stdout)["cookie"]
            self.assertIn(expected, cookie)
            self.assertIn("domain=domain-secret", cookie)
            self.assertNotIn("secure=", cookie)
            self.assertEqual("hostonly=" in cookie, host == "scope.example")

    def test_output_cannot_replace_cookie_jar(self):
        original = self.jar.read_bytes()
        result = self.read("/", "--output", str(self.jar))
        self.error(result, "output_is_cookie_file")
        self.assertEqual(self.requests, [])
        self.assertEqual(self.jar.read_bytes(), original)

    def test_public_json_and_atomic_replace(self):
        self.output.write_bytes(b"old")
        os.chmod(self.output, 0o644)
        previous_inode = self.output.stat().st_ino
        result = self.read(cookies=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.output.read_bytes()), {"cookie": ""})
        self.assertNotEqual(self.output.stat().st_ino, previous_inode)
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        self.assertEqual(sorted(path.name for path in self.directory.iterdir()),
                         [self.jar.name, self.output.name])

    def test_polling_false_then_true_only_emits_final_filter(self):
        result = self.read("/poll", "--until", ".ready", "--interval", "0.01", "--jq", ".attempt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"3\n")
        self.assertEqual(json.loads(result.stderr)["attempts"], 3)
        self.assertEqual(json.loads(self.output.read_bytes()), {"ready": True, "attempt": 3})

    def test_timeout_preserves_previous_output_and_hides_secrets(self):
        self.output.write_bytes(b"previous")
        started = time.monotonic()
        result = self.read("/never?secret=query-secret", "--until", ".ready", "--jq", ".private",
                           "--timeout", "0.3", "--interval", "0.02")
        metadata = self.error(result, "timeout")
        self.assertGreater(metadata["attempts"], 1)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(self.output.read_bytes(), b"previous")

    def test_connection_refused_has_safe_numeric_curl_diagnostic(self):
        self.output.write_bytes(b"previous")
        # Release our OS-assigned ephemeral loopback port immediately before
        # connecting. A bound, non-listening socket blackholes SYNs on macOS.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocked:
            blocked.bind(("127.0.0.1", 0))
            port = blocked.getsockname()[1]
        result = self.read("/", "--url", f"http://127.0.0.1:{port}/?secret=query-secret",
                           "--timeout", "2", "--until", "false")
        metadata = self.error(result, "network_error")
        self.assertEqual(metadata["curl_exit"], 7)
        self.assertEqual(metadata["attempts"], 1)
        self.assertIsNone(metadata["status"])
        self.assertEqual(self.requests, [])
        self.assertEqual(self.output.read_bytes(), b"previous")

    def test_slow_http_timeout_does_not_retry_or_publish(self):
        result = self.read("/slow", "--until", ".ready", "--timeout", "0.08")
        self.error(result, "timeout")
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.output.exists())

    def test_redirect_and_http_errors_stop_without_retry(self):
        for path, code in (("/redirect", "redirect_requires_browser"),
                           ("/status/401", "authentication_or_permission_required"),
                           ("/status/403", "authentication_or_permission_required"),
                           ("/status/429", "rate_limited"), ("/status/500", "http_error")):
            with self.subTest(path=path):
                self.requests.clear()
                self.output.write_bytes(b"previous")
                metadata = self.error(self.read(path + "?secret=query-secret", "--until", "false"), code)
                self.assertEqual(metadata["attempts"], 1)
                self.assertEqual(len(self.requests), 1)
                self.assertNotEqual(self.requests[0][0], "/leaked")
                self.assertEqual(self.output.read_bytes(), b"previous")

    def test_invalid_json_and_jq_preserve_output(self):
        for path, args, code in (("/invalid", [], "invalid_json"),
                                 ("/", ["--jq", ".["], "jq_error"),
                                 ("/", ["--until", ".["], "jq_error"),
                                 ("/", ["--jq", "error(.cookie)"], "jq_error"),
                                 ("/", ["--until", "1"], "predicate_must_return_one_boolean"),
                                 ("/", ["--until", "true,false"], "predicate_must_return_one_boolean")):
            with self.subTest(path=path, args=args):
                self.requests.clear()
                self.output.write_bytes(b"previous")
                self.error(self.read(path, *args), code)
                self.assertEqual(len(self.requests), 1)
                self.assertEqual(self.output.read_bytes(), b"previous")

    def test_invalid_arguments_and_missing_jar_fail_safely(self):
        for args in (("--url", "http://example.invalid?secret=query-secret"),
                     ("--url", "file:///etc/passwd"), ("--timeout", "nan"),
                     ("--interval", "0"), ("--cookies", str(self.directory / "absent"))):
            with self.subTest(args=args):
                self.requests.clear()
                result = self.read("/", *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b"")
                self.assertFalse(json.loads(result.stderr)["output_updated"])
                self.assertNotIn(b"query-secret", result.stderr)
                self.assertEqual(self.requests, [])
                self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
