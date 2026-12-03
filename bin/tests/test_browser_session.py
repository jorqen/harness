"""Regression tests for browser-session using synthetic cookie databases."""
import io
import ctypes
import hashlib
import http.server
import json
import os
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing, redirect_stdout, redirect_stderr
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import quote


SCRIPT = Path(__file__).resolve().parents[1] / "browser-session"
browser_session = SourceFileLoader("browser_session", str(SCRIPT)).load_module()


class RoConnectTest(unittest.TestCase):
    def test_reads_uncheckpointed_wal_snapshot(self):
        """A live Chromium-style WAL is visible without modifying the source DB."""
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "Cookies"
            writer = sqlite3.connect(database)
            self.assertEqual(writer.execute("pragma journal_mode=WAL").fetchone()[0], "wal")
            writer.execute("create table cookies (host_key text)")
            writer.execute("insert into cookies values ('example.test')")
            writer.commit()

            # Keeping the writer open prevents the final close checkpoint; the
            # table and row are therefore present only in Cookies-wal. This is
            # the former execute-time failure: immutable ignores that WAL.
            legacy = sqlite3.connect(
                f"file:{quote(str(database))}?mode=ro&immutable=1", uri=True
            )
            try:
                with self.assertRaises(sqlite3.DatabaseError):
                    legacy.execute("select host_key from cookies").fetchall()
            finally:
                legacy.close()

            connection, snapshot = browser_session.ro_connect(database)
            try:
                self.assertEqual(
                    connection.execute("select host_key from cookies").fetchall(),
                    [("example.test",)],
                )
            finally:
                connection.close()
                Path(snapshot).unlink()
                writer.close()


class CookieExportTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.database = self.directory / "cookies.sqlite"
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute(
                "create table moz_cookies "
                "(host text, path text, isSecure integer, expiry integer, name text, value text)"
            )
            connection.executemany(
                "insert into moz_cookies values (?, '/', 1, 0, 'sid', ?)",
                [(host, "synthetic-" + host) for host in (
                    "allowed.example", "sub.allowed.example", "unrelated.example",
                    "notallowed.example", "allowed.example.evil",
                )],
            )
            connection.commit()
        self.jar = self.directory / "cookies.txt"
        for name, options in (
            ("firefox_cookie_db", {"return_value": str(self.database)}),
            ("aes_key", {"side_effect": AssertionError("real Keychain access")}),
        ):
            patcher = patch.object(browser_session, name, **options)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_cli(self, *arguments):
        output = io.StringIO()
        with patch.object(browser_session.sys, "argv", [
            "browser-session", "--browser", "firefox", *map(str, arguments)
        ]), redirect_stdout(output):
            browser_session.main()
        return output.getvalue()

    def jar_hosts(self):
        return {
            line.split("\t")[0] for line in self.jar.read_text().splitlines()
            if line and not line.startswith("#")
        }

    def test_export_requires_hosts_before_browser_access_or_file_changes(self):
        with patch.object(browser_session, "pick_browser", return_value="firefox") as pick:
            for existing in (False, True):
                with self.subTest(existing=existing):
                    if existing:
                        self.jar.write_text("original")
                    with self.assertRaisesRegex(SystemExit, "хост"):
                        self.run_cli(self.jar)
                    pick.assert_not_called()
                    self.assertEqual(self.jar.exists(), existing)
                    if existing:
                        self.assertEqual(self.jar.read_text(), "original")

    def test_export_limits_exact_and_subdomain_hosts(self):
        for options, expected in (
            ([], {"allowed.example"}),
            (["--sub"], {"allowed.example", "sub.allowed.example"}),
        ):
            with self.subTest(options=options):
                output = self.run_cli(*options, self.jar, "allowed.example")
                self.assertEqual(self.jar_hosts(), expected)
                self.assertNotIn("synthetic-", output)

    def test_options_between_jar_and_hosts_remain_supported(self):
        self.run_cli(self.jar, "--sub", "allowed.example")
        self.assertEqual(self.jar_hosts(), {"allowed.example", "sub.allowed.example"})

    def test_list_respects_hosts_and_keeps_explicit_unfiltered_mode(self):
        for arguments, expected in (
            (["allowed.example"], {"allowed.example"}),
            (["--sub", "allowed.example"], {"allowed.example", "sub.allowed.example"}),
            ([], {"allowed.example", "sub.allowed.example", "unrelated.example",
                  "notallowed.example", "allowed.example.evil"}),
        ):
            with self.subTest(arguments=arguments):
                output = self.run_cli("--list", *arguments)
                self.assertEqual(set(output.splitlines()[1:]), {f"  {host}" for host in expected})
                self.assertFalse(self.jar.exists())
                self.assertNotIn("synthetic-", output)

    def test_new_and_existing_jars_have_private_permissions(self):
        for existing in (False, True):
            with self.subTest(existing=existing):
                if existing:
                    self.jar.write_text("original")
                    self.jar.chmod(0o644)
                self.run_cli(self.jar, "allowed.example")
                self.assertEqual(self.jar.stat().st_mode & 0o777, 0o600)
                self.assertEqual(self.jar_hosts(), {"allowed.example"})

    def test_existing_symlink_is_rejected_without_modifying_target(self):
        target = self.directory / "target"
        target.write_text("original")
        target.chmod(0o644)
        self.jar.symlink_to(target)
        with self.assertRaisesRegex(SystemExit, "символическ"):
            self.run_cli(self.jar, "allowed.example")
        self.assertTrue(self.jar.is_symlink())
        self.assertEqual(target.read_text(), "original")
        self.assertEqual(target.stat().st_mode & 0o777, 0o644)

    def test_symlink_created_during_export_cannot_redirect_cookie_write(self):
        target = self.directory / "target"
        target.write_text("original")
        replace = os.replace

        def replace_after_symlink(source, destination):
            self.jar.symlink_to(target)
            replace(source, destination)

        with patch.object(browser_session.os, "replace", side_effect=replace_after_symlink) as swap:
            self.run_cli(self.jar, "allowed.example")
        swap.assert_called_once()
        self.assertEqual(target.read_text(), "original")
        self.assertFalse(self.jar.is_symlink())
        self.assertEqual(self.jar_hosts(), {"allowed.example"})
        self.assertEqual(self.jar.stat().st_mode & 0o777, 0o600)

    def test_failed_replacement_preserves_existing_jar_and_removes_temporary_secrets(self):
        self.jar.write_text("original")
        before = set(self.directory.iterdir())
        with patch.object(browser_session.os, "replace", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                self.run_cli(self.jar, "allowed.example")
        self.assertEqual(self.jar.read_text(), "original")
        self.assertEqual(set(self.directory.iterdir()), before)


class ChromiumListingTest(unittest.TestCase):
    def test_host_listing_never_reads_keychain_or_decrypts_cookies(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "Cookies"
            with closing(sqlite3.connect(database)) as connection:
                connection.execute("create table cookies (host_key text)")
                connection.executemany("insert into cookies values (?)", [
                    (".allowed.example",), ("sub.allowed.example",),
                    ("allowed.example.evil",), ("unrelated.example",),
                ])
                connection.commit()
            with patch.object(browser_session, "chromium_cookie_db", return_value=str(database)), \
                 patch.object(browser_session, "aes_key", side_effect=AssertionError("Keychain read")), \
                 patch.object(browser_session, "decrypt", side_effect=AssertionError("cookie decryption")):
                for browser in browser_session.CHROMIUM:
                    with self.subTest(browser=browser):
                        rows, hosts = browser_session.collect(
                            browser, ("allowed.example",), True, False, names_only=True,
                        )
                        self.assertEqual(rows, [])
                        self.assertEqual(hosts, {"allowed.example", "sub.allowed.example"})

    def test_keychain_denial_preserves_jar_and_removes_database_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            database, jar = Path(directory) / "Cookies", Path(directory) / "cookies.txt"
            with closing(sqlite3.connect(database)) as connection:
                connection.execute("create table cookies (host_key text, path text, is_secure integer, "
                                   "expires_utc integer, name text, value text, encrypted_value blob)")
                connection.execute("insert into cookies values ('allowed.example','/',1,0,'sid','',?)", (b'v10ciphertext',))
                connection.commit()
            jar.write_text("original")
            snapshots = []
            real_connect = browser_session.ro_connect

            def capture_snapshot(path):
                connection, snapshot = real_connect(path)
                snapshots.append(Path(snapshot))
                return connection, snapshot

            with patch.object(browser_session, "chromium_cookie_db", return_value=str(database)), \
                 patch.object(browser_session, "aes_key", side_effect=browser_session.KeychainError("read", -25293)), \
                 patch.object(browser_session, "ro_connect", side_effect=capture_snapshot), \
                 patch.object(browser_session.sys, "argv", ["browser-session", "--browser", "yandex", str(jar), "allowed.example"]):
                with self.assertRaisesRegex(SystemExit, "OSStatus -25293.*сессия сайта не проверялась"):
                    browser_session.main()
            self.assertEqual(jar.read_text(), "original")
            self.assertTrue(snapshots)
            self.assertTrue(all(not path.exists() for path in snapshots))


class NoninteractiveKeychainTest(unittest.TestCase):
    def security(self, status=0, previous=True):
        security, events = Mock(), []
        buffer = ctypes.create_string_buffer(b"synthetic password")

        def get_allowed(pointer):
            ctypes.cast(pointer, ctypes.POINTER(ctypes.c_ubyte))[0] = previous
            events.append("get")
            return 0

        def set_allowed(value):
            events.append(("set", bool(value)))
            return 0

        def find_password(keychain, size, service, account_size, account, length, value, item):
            events.append("find")
            if status == 0:
                ctypes.cast(length, ctypes.POINTER(ctypes.c_uint32))[0] = len(buffer.value)
                ctypes.cast(value, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.cast(buffer, ctypes.c_void_p)
            return status

        security.SecKeychainGetUserInteractionAllowed.side_effect = get_allowed
        security.SecKeychainSetUserInteractionAllowed.side_effect = set_allowed
        security.SecKeychainFindGenericPassword.side_effect = find_password
        security.SecKeychainItemFreeContent.side_effect = lambda *args: events.append("free") or 0
        return security, events

    def test_success_disables_interaction_before_read_and_frees_secret(self):
        for previous in (False, True):
            with self.subTest(previous=previous):
                security, events = self.security(previous=previous)
                with patch.object(browser_session.sys, "platform", "darwin"), \
                     patch.object(browser_session.ctypes, "CDLL", return_value=security):
                    key = browser_session.aes_key("fixture Safe Storage")
                self.assertEqual(key, browser_session.hashlib.pbkdf2_hmac(
                    "sha1", b"synthetic password", b"saltysalt", 1003, 16,
                ))
                self.assertEqual(events, ["get", ("set", False), "find", "free", ("set", previous)])

    def test_denial_does_not_retry_with_an_interactive_cli(self):
        security, events = self.security(status=-25308)
        with patch.object(browser_session.sys, "platform", "darwin"), \
             patch.object(browser_session.ctypes, "CDLL", return_value=security), \
             patch.object(browser_session.subprocess, "run", side_effect=AssertionError("interactive fallback")):
            with self.assertRaises(browser_session.KeychainError) as failure:
                browser_session.aes_key("fixture Safe Storage")
            self.assertEqual(failure.exception.status, -25308)
        self.assertEqual(events, ["get", ("set", False), "find", ("set", True)])

    def test_cannot_disable_interaction_means_no_secret_lookup(self):
        security, _ = self.security()
        security.SecKeychainSetUserInteractionAllowed.side_effect = None
        security.SecKeychainSetUserInteractionAllowed.return_value = -1
        with patch.object(browser_session.sys, "platform", "darwin"), \
             patch.object(browser_session.ctypes, "CDLL", return_value=security):
            with self.assertRaises(browser_session.KeychainError):
                browser_session.aes_key("fixture Safe Storage")
        security.SecKeychainFindGenericPassword.assert_not_called()

    def test_read_exception_restores_interaction(self):
        security, events = self.security()
        security.SecKeychainFindGenericPassword.side_effect = RuntimeError("fixture failure")
        with patch.object(browser_session.sys, "platform", "darwin"), \
             patch.object(browser_session.ctypes, "CDLL", return_value=security):
            with self.assertRaisesRegex(RuntimeError, "fixture failure"):
                browser_session.aes_key("fixture Safe Storage")
        self.assertEqual(events, ["get", ("set", False), ("set", True)])



class NativeKeychainBridgeTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.helper = Path(temporary.name) / "keychain-helper"
        patcher = patch.object(browser_session, "KEYCHAIN_HELPER", self.helper)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_helper(self, body):
        self.helper.write_text("#!" + browser_session.sys.executable + "\n" + body)
        self.helper.chmod(0o700)

    def test_derived_key_travels_only_through_private_pipe(self):
        self.write_helper("import os,sys\n"
                          "assert sys.argv[1] == '--key-fd'\n"
                          "fd=int(sys.argv[2]); assert fd >= 3\n"
                          "os.write(fd, bytes(range(16)))\n")
        with patch.object(browser_session, "keychain_password", side_effect=AssertionError("legacy reader")):
            self.assertEqual(browser_session.aes_key("Yandex Safe Storage"), bytes(range(16)))

    def test_bad_key_or_unexpected_output_is_rejected_without_disclosure(self):
        for body in ("import os,sys; os.write(int(sys.argv[2]), b'synthetic-short')",
                     "import os,sys; os.write(int(sys.argv[2]), bytes(range(16))); print('synthetic-secret')"):
            with self.subTest(body=body):
                self.write_helper(body)
                with self.assertRaises(browser_session.SessionError) as caught:
                    browser_session.aes_key("Yandex Safe Storage")
                self.assertNotIn("synthetic-secret", str(caught.exception))

    def test_denial_never_retries_with_legacy_or_interactive_reader(self):
        self.write_helper("import sys\n"
                          "sys.stderr.write('{\"osstatus\":-25293,\"extra\":\"synthetic-secret\"}')\n"
                          "sys.exit(1)\n")
        with patch.object(browser_session, "keychain_password", side_effect=AssertionError("legacy retry")):
            with self.assertRaises(browser_session.KeychainError) as caught:
                browser_session.aes_key("Yandex Safe Storage")
        self.assertEqual(caught.exception.status, -25293)
        self.assertNotIn("synthetic-secret", str(caught.exception))

    def test_probe_and_explicit_authorization_have_distinct_modes(self):
        self.write_helper("import json,sys\n"
                          "assert sys.argv[1] in ('--probe','--authorize')\n"
                          "print(json.dumps({'ok':True,'osstatus':0,'noninteractive':sys.argv[1]=='--probe'}))\n")
        self.assertTrue(browser_session.native_keychain_control()["noninteractive"])
        self.assertFalse(browser_session.native_keychain_control(authorize=True)["noninteractive"])

    def test_keychain_cli_validation_happens_before_helper(self):
        for options in (("--authorize-keychain", "--browser", "firefox"),
                        ("--check-keychain", "--list"),
                        ("--authorize-keychain", "jar", "allowed.example"),
                        ("--check-keychain", "--from-export", "file")):
            with self.subTest(options=options):
                with patch.object(browser_session, "native_keychain_control") as control, \
                     patch.object(browser_session.sys, "argv", ["browser-session", *options]), redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as caught:
                        browser_session.main()
                    self.assertNotEqual(caught.exception.code, 0)
                    control.assert_not_called()

    def test_missing_native_helper_retains_noninteractive_legacy_behavior(self):
        with patch.object(browser_session, "keychain_password", return_value=b"synthetic") as legacy:
            self.assertEqual(browser_session.aes_key("Yandex Safe Storage"),
                             hashlib.pbkdf2_hmac("sha1", b"synthetic", b"saltysalt", 1003, 16))
        legacy.assert_called_once_with("Yandex Safe Storage")


class ImportedSessionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.source, self.jar = self.directory / "export", self.directory / "jar"
        for name in ("pick_browser", "keychain_password"):
            patcher = patch.object(browser_session, name, side_effect=AssertionError("browser/Keychain read"))
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_cli(self, *options):
        output = io.StringIO()
        with patch.object(browser_session.sys, "argv", ["browser-session", "--from-export", str(self.source),
                                                      *options, str(self.jar), "allowed.example"]), redirect_stdout(output):
            browser_session.main()
        self.assertNotIn("synthetic-secret", output.getvalue())

    def test_netscape_filters_host_expiry_and_preserves_empty_and_httponly_values(self):
        self.source.write_text(
            "# Netscape HTTP Cookie File\n"
            "#HttpOnly_allowed.example\tFALSE\t/\tTRUE\t0\tsid\tsynthetic-secret\n"
            "allowed.example\tFALSE\t/\tTRUE\t0\tempty\t\n"
            "allowed.example\tFALSE\t/\tTRUE\t1\texpired\told\n"
            "sub.allowed.example\tFALSE\t/\tFALSE\t0\tsub\tsynthetic-secret\n"
            "allowed.example.evil\tFALSE\t/\tTRUE\t0\tsid\tsynthetic-secret\n"
            "unrelated.example\tFALSE\t/\tTRUE\t0\tsid\tsynthetic-secret\n"
        )
        for options, expected in (([], 2), (["--sub"], 3), (["--all"], 3)):
            with self.subTest(options=options):
                self.run_cli(*options)
                lines = [line for line in self.jar.read_text().splitlines() if not line.startswith("#")]
                self.assertEqual(len(lines), expected)
                self.assertTrue(any(line.endswith("\tempty\t") for line in lines))
                self.assertFalse(any("unrelated.example" in line or "allowed.example.evil" in line for line in lines))
                self.assertEqual(self.jar.stat().st_mode & 0o777, 0o600)

    def test_cookie_editor_json_uses_session_and_expiry_fields(self):
        self.source.write_text(json.dumps([
            {"domain": "allowed.example", "path": "/private", "secure": True,
             "httpOnly": True, "session": True, "name": "sid", "value": "synthetic-secret"},
            {"domain": "allowed.example", "name": "old", "value": "old", "expirationDate": 1},
        ]))
        self.run_cli()
        self.assertIn("allowed.example\tFALSE\t/private\tTRUE\t0\tsid\tsynthetic-secret", self.jar.read_text())
        self.assertNotIn("\told\t", self.jar.read_text())

    def test_netscape_domain_cookie_keeps_tailmatch_semantics(self):
        self.source.write_text("allowed.example\tTRUE\t/\tTRUE\t0\tsid\tsynthetic-secret\n")
        self.run_cli()
        self.assertIn(".allowed.example\tTRUE\t/", self.jar.read_text())

    def test_import_preserves_cookie_scope_in_actual_curl_requests(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = self.headers.get("Cookie", "").encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]

        def request(jar):
            return subprocess.run([
                "curl", "-sS", "--max-time", "5", "--noproxy", "*",
                "--resolve", f"sub.allowed.example:{port}:127.0.0.1",
                "-b", str(jar), f"http://sub.allowed.example:{port}/",
            ], capture_output=True, check=True, timeout=10).stdout

        try:
            for domain, tailmatch in ((".allowed.example", False), ("allowed.example", True)):
                reference = self.directory / "reference.cookies"
                reference.write_text(f"{domain}\t{str(tailmatch).upper()}\t/\tFALSE\t0\tsid\tsynthetic-secret\n")
                expected = request(reference)
                self.assertEqual(bool(expected), tailmatch)
                for format in ("netscape", "json"):
                    with self.subTest(domain=domain, tailmatch=tailmatch, format=format):
                        if format == "netscape":
                            self.source.write_text(reference.read_text())
                        else:
                            self.source.write_text(json.dumps([{
                                "domain": domain, "hostOnly": not tailmatch, "path": "/", "secure": False,
                                "name": "sid", "value": "synthetic-secret",
                            }]))
                        self.run_cli()
                        self.assertEqual(request(self.jar), expected)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())

    def test_malformed_or_empty_export_preserves_existing_jar_without_secret_errors(self):
        secret = "synthetic-secret"
        for raw in ("", "# Netscape HTTP Cookie File\n", secret,
                    '[{"domain":"allowed.example","value":"' + secret + '"}]',
                    json.dumps([{"domain": "allowed.example", "name": "sid", "value": secret + "\nother"}])):
            with self.subTest(raw=raw):
                self.source.write_text(raw)
                self.jar.write_text("original")
                with self.assertRaises(SystemExit) as failure:
                    self.run_cli()
                self.assertNotIn(secret, str(failure.exception))
                self.assertEqual(self.jar.read_text(), "original")


class ChromiumExportTest(unittest.TestCase):
    key = bytes(range(16))  # Synthetic fixture key, unrelated to the browser.

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.database, self.jar = self.directory / "Cookies", self.directory / "jar"
        with closing(sqlite3.connect(self.database)) as con:
            con.execute("create table cookies (host_key text, path text, is_secure integer, "
                        "expires_utc integer, name text, value text, encrypted_value blob)")
            con.execute("create table meta (key text, value text)")
            con.execute("insert into meta values ('version','24')")
            con.commit()
        patcher = patch.object(browser_session, "chromium_cookie_db", return_value=str(self.database))
        patcher.start()
        self.addCleanup(patcher.stop)

    def insert(self, host="allowed.example", value="", encrypted=b"", expiry=0, name="sid"):
        with closing(sqlite3.connect(self.database)) as con:
            con.execute("insert into cookies values (?, '/', 1, ?, ?, ?, ?)", (host, expiry, name, value, encrypted))
            con.commit()

    def encrypt(self, value, host="allowed.example"):
        plaintext = hashlib.sha256(host.encode()).digest() + value.encode()
        return b"v10" + subprocess.run(
            ["openssl", "enc", "-aes-128-cbc", "-e", "-K", self.key.hex(), "-iv", (b" " * 16).hex()],
            input=plaintext, capture_output=True, check=True, timeout=10,
        ).stdout

    def test_plaintext_and_empty_cookies_do_not_need_keychain(self):
        self.insert(value="synthetic-secret")
        self.insert(name="empty")
        self.insert(host="unrelated.example", encrypted=b"v10bad")
        self.insert(encrypted=b"v10expired", expiry=1, name="expired")
        with patch.object(browser_session, "aes_key", side_effect=AssertionError("Keychain read")):
            rows, _ = browser_session.collect("yandex", ("allowed.example",), False, False)
        self.assertEqual({row[4]: row[5] for row in rows}, {"sid": "synthetic-secret", "empty": ""})

    def test_encrypted_cookie_is_bound_to_database_host(self):
        self.insert(value="", encrypted=self.encrypt("синтетический секрет"))
        with patch.object(browser_session, "aes_key", return_value=self.key):
            rows, _ = browser_session.collect("yandex", ("allowed.example",), False, False)
        self.assertEqual(rows[0][5], "синтетический секрет")

    @unittest.skipUnless(browser_session.sys.platform == "darwin", "macOS CommonCrypto")
    def test_cookie_decryption_does_not_pass_key_to_a_subprocess(self):
        encrypted = self.encrypt("synthetic secret")
        with patch.object(browser_session.subprocess, "run", side_effect=AssertionError("key in argv")):
            self.assertEqual(browser_session.decrypt(encrypted, self.key, True, "allowed.example"),
                             "synthetic secret")

    def test_all_keeps_historical_cookie_expired_instead_of_turning_it_into_session(self):
        self.insert(value="old", expiry=1)
        rows, _ = browser_session.collect("yandex", ("allowed.example",), False, True)
        self.assertEqual(rows[0][3], 1)

    def test_corrupt_cookie_cannot_replace_jar_and_snapshot_is_cleaned(self):
        for encrypted in (self.encrypt("secret", "foreign.example"), b"v10broken", b"v20unsupported"):
            with self.subTest(encrypted=encrypted[:3]):
                with closing(sqlite3.connect(self.database)) as con:
                    con.execute("delete from cookies")
                    con.commit()
                self.insert(encrypted=encrypted)
                self.jar.write_text("original")
                snapshots = []
                real_connect = browser_session.ro_connect

                def capture_snapshot(path):
                    con, snapshot = real_connect(path)
                    snapshots.append(Path(snapshot))
                    return con, snapshot

                with patch.object(browser_session, "aes_key", return_value=self.key), \
                     patch.object(browser_session, "ro_connect", side_effect=capture_snapshot), \
                     patch.object(browser_session.sys, "argv", ["browser-session", "--browser", "yandex", str(self.jar), "allowed.example"]):
                    with self.assertRaises(SystemExit):
                        browser_session.main()
                self.assertEqual(self.jar.read_text(), "original")
                self.assertTrue(snapshots)
                self.assertTrue(all(not path.exists() for path in snapshots))


class BearerAuthTest(unittest.TestCase):
    host = "lkip2.nalog.ru"
    now = 1_800_000_000_000

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.database = self.directory / "Default" / "Cookies"
        self.database.parent.mkdir()
        self.database.touch()
        self.log = self.directory / "Default" / "Local Storage" / "leveldb" / "000003.log"
        self.log.parent.mkdir(parents=True)
        patcher = patch.object(browser_session, "chromium_cookie_db", return_value=str(self.database))
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def varint(value):
        encoded = bytearray()
        while value >= 128:
            encoded.append((value & 127) | 128)
            value >>= 7
        encoded.append(value)
        return bytes(encoded)

    @staticmethod
    def crc32c(data):
        crc = 0xFFFFFFFF
        for byte in data:
            crc ^= byte
            for _ in range(8):
                crc = (crc >> 1) ^ (0x82F63B78 if crc & 1 else 0)
        return crc ^ 0xFFFFFFFF

    @classmethod
    def masked_crc32c(cls, data):
        crc = cls.crc32c(data)
        return (((crc >> 15) | (crc << 17)) & 0xFFFFFFFF) + 0xA282EAD8 & 0xFFFFFFFF

    @classmethod
    def batch(cls, entries, sequence, corrupt_crc=False):
        payload = sequence.to_bytes(8, "little") + len(entries).to_bytes(4, "little")
        for tag, key, value in entries:
            payload += bytes([tag]) + cls.varint(len(key)) + key
            if tag == 1:
                payload += cls.varint(len(value)) + value
        checksum = bytearray(cls.masked_crc32c(b"\x01" + payload).to_bytes(4, "little"))
        if corrupt_crc:
            checksum[0] ^= 1
        return bytes(checksum) + len(payload).to_bytes(2, "little") + b"\x01" + payload

    @staticmethod
    def key(host, name):
        return b"_https://" + host.encode() + b"\x00\x01" + name.encode()

    @staticmethod
    def value(text, utf16=False):
        return (b"\x00" + text.encode("utf-16le")) if utf16 else (b"\x01" + text.encode())

    def put(self, name, value, host=None, utf16=False):
        return 1, self.key(host or self.host, name), self.value(value, utf16)

    def write_batches(self, *batches):
        self.log.write_bytes(b"".join(batches))

    @classmethod
    def snappy_literal(cls, data):
        encoded = bytearray(cls.varint(len(data)))
        for start in range(0, len(data), 50):
            chunk = data[start:start + 50]
            encoded.append((len(chunk) - 1) << 2)
            encoded.extend(chunk)
        return bytes(encoded)

    @classmethod
    def block(cls, entries, compression=0, corrupt_crc=False, restart_offset=0):
        body = bytearray()
        for sequence, tag, key, value in entries:
            internal_key = key + ((sequence << 8) | tag).to_bytes(8, "little")
            body.extend(cls.varint(0))
            body.extend(cls.varint(len(internal_key)))
            body.extend(cls.varint(len(value)))
            body.extend(internal_key)
            body.extend(value)
        body.extend(restart_offset.to_bytes(4, "little") + b"\x01\0\0\0")
        if compression == 1:
            body = cls.snappy_literal(bytes(body))
        checksum = bytearray(cls.masked_crc32c(bytes([compression]) + body).to_bytes(4, "little"))
        if corrupt_crc:
            checksum[0] ^= 1
        return bytes(body) + bytes([compression]) + checksum

    @classmethod
    def sstable(cls, entries, compression=0, corrupt_crc=False, restart_offset=0, handle_suffix=b""):
        data_block = cls.block(entries, compression, corrupt_crc, restart_offset)
        handle = cls.varint(0) + cls.varint(len(data_block) - 5) + handle_suffix
        index_body = cls.varint(0) + cls.varint(5) + cls.varint(len(handle)) + b"index" + handle
        index_body += b"\0" * 4 + b"\x01\0\0\0"
        index_crc = cls.masked_crc32c(b"\0" + index_body).to_bytes(4, "little")
        index_block = index_body + b"\0" + index_crc
        footer = cls.varint(0) + cls.varint(0) + cls.varint(len(data_block)) + cls.varint(len(index_body))
        footer += b"\0" * (40 - len(footer)) + b"\x57\xfb\x80\x8b\x24\x75\x47\xdb"
        return data_block + index_block + footer

    def test_reads_latest_token_from_snappy_sstable(self):
        self.write_batches(self.batch([
            self.put("token", "old-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1))
        table = self.log.with_name("000005.ldb")
        table.write_bytes(self.sstable([
            (10, 1, self.key(self.host, "token"), self.value("new-secret")),
            (10, 1, self.key(self.host, "expires_in"), self.value(str(self.now + 1000))),
        ], compression=1))
        token = browser_session.read_bearer_token("unused", self.host, now=self.now)
        self.assertEqual(token, "new-secret")

    def test_snappy_decompresses_overlapping_copy(self):
        compressed = b"\x06\x08abc\x0a\x03\x00"
        self.assertEqual(browser_session.snappy_decompress(compressed), b"abcabc")

    def test_finds_local_storage_next_to_network_cookies(self):
        database = self.directory / "Other" / "Network" / "Cookies"
        database.parent.mkdir(parents=True)
        database.touch()
        log = self.directory / "Other" / "Local Storage" / "leveldb" / "000003.log"
        log.parent.mkdir(parents=True)
        log.write_bytes(self.batch([
            self.put("token", "legacy-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1))
        with patch.object(browser_session, "chromium_cookie_db", return_value=str(database)):
            token = browser_session.read_bearer_token("unused", self.host, now=self.now)
        self.assertEqual(token, "legacy-secret")

    def test_wal_continues_after_block_padding(self):
        first = self.batch([
            self.put("token", "old-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1)
        second = self.batch([self.put("token", "new-secret")], 2)
        self.log.write_bytes(first + b"\0" * (32768 - len(first)) + second)
        token = browser_session.read_bearer_token("unused", self.host, now=self.now)
        self.assertEqual(token, "new-secret")

    def test_wal_reads_fragmented_record_across_blocks(self):
        filler = self.put("filler", "x" * 40000)
        full = self.batch([
            self.put("token", "new-secret"),
            self.put("expires_in", str(self.now + 1000)),
            filler,
        ], 1)
        first = full[7:32768]
        last = full[32768:]
        first_record = self.masked_crc32c(b"\x02" + first).to_bytes(4, "little") + len(first).to_bytes(2, "little") + b"\x02" + first
        last_record = self.masked_crc32c(b"\x04" + last).to_bytes(4, "little") + len(last).to_bytes(2, "little") + b"\x04" + last
        self.log.write_bytes(first_record + last_record)
        token = browser_session.read_bearer_token("unused", self.host, now=self.now)
        self.assertEqual(token, "new-secret")

    def test_wal_accepts_partial_record_at_eof(self):
        valid = self.batch([
            self.put("token", "legacy-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1)
        partial = b"\0" * 4 + b"\x20\0\x01" + b"\x01"
        self.log.write_bytes(valid + partial)
        token = browser_session.read_bearer_token("unused", self.host, now=self.now)
        self.assertEqual(token, "legacy-secret")

    def test_crc32c_known_vector(self):
        self.assertEqual(browser_session.crc32c(b"123456789"), 0xE3069283)
        self.assertEqual(browser_session.masked_crc32c(b"123456789"), 0xC78AB0E5)

    def test_rejects_bad_wal_crc(self):
        self.write_batches(self.batch([
            self.put("token", "legacy-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1, corrupt_crc=True))
        with self.assertRaises(browser_session.SessionError):
            browser_session.read_bearer_token("unused", self.host, now=self.now)

    def test_reads_sstable_with_chromium_specific_crc_field(self):
        self.write_batches(self.batch([
            self.put("token", "old-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1))
        table = self.log.with_name("000005.ldb")
        table.write_bytes(self.sstable([
            (10, 1, self.key(self.host, "token"), self.value("new-secret")),
            (10, 1, self.key(self.host, "expires_in"), self.value(str(self.now + 1000))),
        ], corrupt_crc=True))
        token = browser_session.read_bearer_token("unused", self.host, now=self.now)
        self.assertEqual(token, "new-secret")

    def test_rejects_unknown_sstable_value_type(self):
        self.write_batches(self.batch([
            self.put("token", "old-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1))
        table = self.log.with_name("000005.ldb")
        table.write_bytes(self.sstable([
            (10, 2, self.key(self.host, "token"), self.value("new-secret")),
            (10, 1, self.key(self.host, "expires_in"), self.value(str(self.now + 1000))),
        ]))
        with self.assertRaises(browser_session.SessionError):
            browser_session.read_bearer_token("unused", self.host, now=self.now)

    def test_rejects_trailing_block_handle_garbage(self):
        self.write_batches(self.batch([
            self.put("token", "old-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1))
        table = self.log.with_name("000005.ldb")
        table.write_bytes(self.sstable([
            (10, 1, self.key(self.host, "token"), self.value("new-secret")),
            (10, 1, self.key(self.host, "expires_in"), self.value(str(self.now + 1000))),
        ], handle_suffix=b"x"))
        with self.assertRaises(browser_session.SessionError):
            browser_session.read_bearer_token("unused", self.host, now=self.now)

    def test_rejects_invalid_restart_offset(self):
        self.write_batches(self.batch([
            self.put("token", "old-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1))
        table = self.log.with_name("000005.ldb")
        table.write_bytes(self.sstable([
            (10, 1, self.key(self.host, "token"), self.value("new-secret")),
            (10, 1, self.key(self.host, "expires_in"), self.value(str(self.now + 1000))),
        ], restart_offset=1))
        with self.assertRaises(browser_session.SessionError):
            browser_session.read_bearer_token("unused", self.host, now=self.now)

    def test_reads_latest_token_by_sequence(self):
        self.write_batches(
            self.batch([self.put("access_token", "old-secret"), self.put("expires_in", str(self.now + 1000))], 1),
            self.batch([self.put("access_token", "new-secret", utf16=True)], 2),
        )
        token = browser_session.read_bearer_token("unused", self.host, now=self.now)
        self.assertEqual(token, "new-secret")

    def test_reads_values_from_all_write_ahead_logs(self):
        self.write_batches(self.batch([
            self.put("token", "legacy-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1))
        newer = self.log.with_name("000004.log")
        newer.write_bytes(self.batch([
            self.put("unrelated", "other-value"),
        ], 2))
        token = browser_session.read_bearer_token("unused", self.host, now=self.now)
        self.assertEqual(token, "legacy-secret")

    def test_ignores_leveldb_files_removed_during_rotation(self):
        self.write_batches(self.batch([
            self.put("token", "legacy-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1))
        missing = self.log.with_name("removed.log")
        with patch.object(browser_session, "chromium_local_storage_logs", return_value=[str(self.log), str(missing)]), \
             patch.object(browser_session, "chromium_local_storage_tables", return_value=[]):
            token = browser_session.read_bearer_token("unused", self.host, now=self.now)
        self.assertEqual(token, "legacy-secret")

    def test_reads_legacy_token_when_modern_key_is_absent(self):
        self.write_batches(self.batch([
            self.put("token", "legacy-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1))
        token = browser_session.read_bearer_token("unused", self.host, now=self.now)
        self.assertEqual(token, "legacy-secret")

    def test_does_not_substitute_idp_token_for_expired_api_token(self):
        self.write_batches(
            self.batch([
                self.put("token", "expired-legacy-secret"),
                self.put("expires_in", str(self.now - 1000)),
            ], 1),
            self.batch([
                self.put("elk::idp::access_token", "fresh-idp-secret"),
                self.put("elk::idp::expires_in", str(self.now + 1000)),
            ], 2),
        )
        with self.assertRaises(browser_session.SessionError) as failure:
            browser_session.read_bearer_token("unused", self.host, now=self.now)
        self.assertNotIn("fresh-idp-secret", str(failure.exception))

    def test_uses_idp_token_for_a_compatible_service(self):
        host = "other.example"
        self.write_batches(self.batch([
            self.put("elk::idp::access_token", "fresh-idp-secret", host=host),
            self.put("elk::idp::expires_in", str(self.now + 1000), host=host),
        ], 1))
        token = browser_session.read_bearer_token("unused", host, now=self.now)
        self.assertEqual(token, "fresh-idp-secret")

    def test_allows_legacy_token_without_expiry_for_compatible_service(self):
        host = "lkfl2.nalog.ru"
        self.write_batches(self.batch([
            self.put("token", "legacy-secret", host=host),
        ], 1))
        token = browser_session.read_bearer_token("unused", host, now=self.now)
        self.assertEqual(token, "legacy-secret")

    def test_refresh_uses_official_fns_payload_and_returns_new_token(self):
        self.write_batches(self.batch([
            self.put("token", "expired-secret"),
            self.put("refresh_token", "refresh+/=secret"),
            self.put("inn", "synthetic-inn"),
            self.put("loginType", "synthetic-login"),
        ], 1))
        requests = []
        authorizations = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                authorizations.append(self.headers.get("Authorization"))
                body = json.dumps({"token": "fresh-secret", "refresh_token": "new-refresh", "expires_in": 3600}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = f"http://127.0.0.1:{server.server_address[1]}/api/v1/token"
            token = browser_session.refresh_bearer_token("yandex", "lkip2.nalog.ru", endpoint=endpoint)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.assertEqual(token, "fresh-secret")
        self.assertEqual(requests, [{
            "grant_type": "refresh_token",
            "refresh_token": "refresh+/=secret",
            "inn": "synthetic-inn",
            "loginType": "synthetic-login",
            "is_mf_request": False,
        }])
        self.assertEqual(authorizations, ["Bearer expired-secret"])

    def test_refresh_error_does_not_disclose_refresh_token(self):
        import gc
        import warnings

        self.write_batches(self.batch([
            self.put("refresh_token", "refresh+/=secret"),
            self.put("inn", "synthetic-inn"),
            self.put("loginType", "synthetic-login"),
        ], 1))

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(401)
                self.end_headers()

            def log_message(self, *_):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                endpoint = f"http://127.0.0.1:{server.server_address[1]}/api/v1/token"
                with self.assertRaises(browser_session.SessionError) as failure:
                    browser_session.refresh_bearer_token("yandex", "lkip2.nalog.ru", endpoint=endpoint)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
            gc.collect()
        self.assertNotIn("refresh+/=secret", str(failure.exception))
        self.assertEqual([warning for warning in caught if issubclass(warning.category, ResourceWarning)], [])

    def test_refresh_http_error_is_closed(self):
        self.write_batches(self.batch([
            self.put("refresh_token", "refresh+/=secret"),
            self.put("inn", "synthetic-inn"),
            self.put("loginType", "synthetic-login"),
        ], 1))
        error = browser_session.http_error.HTTPError(
            "https://lkip2.nalog.ru/api/v1/token", 401, "Unauthorized", {}, io.BytesIO(),
        )
        with patch.object(browser_session.http_request, "urlopen", side_effect=error):
            with self.assertRaises(browser_session.SessionError):
                browser_session.refresh_bearer_token("yandex", "lkip2.nalog.ru")
        self.assertTrue(error.fp.closed)

    def test_refresh_rejects_unknown_service(self):
        with self.assertRaises(browser_session.SessionError):
            browser_session.refresh_bearer_token("yandex", "unknown.example")

    def test_latest_delete_wrong_origin_and_expiry_are_rejected_without_disclosure(self):
        cases = {
            "deleted": self.batch([
                self.put("access_token", "synthetic-secret"),
                self.put("expires_in", str(self.now + 1000)),
            ], 1) + self.batch([(0, self.key(self.host, "access_token"), b"")], 2),
            "wrong-origin": self.batch([
                self.put("access_token", "synthetic-secret", host="other.example"),
                self.put("expires_in", str(self.now + 1000), host="other.example"),
            ], 1),
            "expired": self.batch([
                self.put("access_token", "synthetic-secret"),
                self.put("expires_in", str(self.now - 1)),
            ], 1),
            "missing-expiry": self.batch([self.put("access_token", "synthetic-secret")], 1),
        }
        for name, contents in cases.items():
            with self.subTest(name=name):
                self.write_batches(contents)
                with self.assertRaises(browser_session.SessionError) as failure:
                    browser_session.read_bearer_token("unused", self.host, now=self.now)
                self.assertNotIn("synthetic-secret", str(failure.exception))

    def test_malformed_record_is_rejected_without_disclosure(self):
        self.log.write_bytes(b"\0" * 4 + b"\x20\0\x63" + b"synthetic-secret")
        with self.assertRaises(browser_session.SessionError) as failure:
            browser_session.read_bearer_token("unused", self.host, now=self.now)
        self.assertNotIn("synthetic-secret", str(failure.exception))

    def test_config_is_private_and_invalid_token_preserves_existing_file(self):
        config = self.directory / "curl-auth.conf"
        browser_session.write_bearer_config(config, "synthetic-secret")
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(config.read_text(), 'header = "Authorization: Bearer synthetic-secret"\n')
        with self.assertRaises(browser_session.SessionError) as failure:
            browser_session.write_bearer_config(config, "bad\nInjected-Header")
        self.assertNotIn("Injected-Header", str(failure.exception))
        self.assertEqual(config.read_text(), 'header = "Authorization: Bearer synthetic-secret"\n')

    def test_cli_writes_secret_free_output_and_curl_sends_bearer_header(self):
        self.write_batches(self.batch([
            self.put("access_token", "synthetic-secret"),
            self.put("expires_in", str(self.now + 1000)),
        ], 1))
        config = self.directory / "curl-auth.conf"
        output = io.StringIO()
        with patch.object(browser_session, "pick_browser", return_value="yandex"), \
             patch.object(browser_session.sys, "argv", ["browser-session", "--bearer-auth", str(config), self.host]), \
             patch.object(browser_session.time, "time", return_value=self.now / 1000), \
             redirect_stdout(output):
            browser_session.main()
        self.assertNotIn("synthetic-secret", output.getvalue())

        received = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                received.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run([
                "curl", "-sS", "--max-time", "5", "--noproxy", "*", "--config", str(config),
                f"http://127.0.0.1:{server.server_address[1]}/",
            ], capture_output=True, check=True, timeout=10)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.assertEqual(received, ["Bearer synthetic-secret"])


if __name__ == "__main__":
    unittest.main()
