"""Exercise the compiled helper; only the Security boundary is synthetic.

No personal Keychain item is read, created, or changed by these tests.
"""
import hashlib
import json
import os
from pathlib import Path
import pty
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "skills/browser-session/scripts/keychain.c"
BUILD = SOURCE.with_name("build_keychain.py")
PASSWORD = b"synthetic safe storage password"
KEY = hashlib.pbkdf2_hmac("sha1", PASSWORD, b"saltysalt", 1003, 16)

# Compile-time substitution is confined to this fixture. The installed C source
# contains neither an environment bypass nor a second Keychain implementation.
FIXTURE = r'''
#include <Security/Security.h>
#include <CommonCrypto/CommonKeyDerivation.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static Boolean interaction;
static unsigned int set_calls;
static OSStatus configured(const char *name) {
    const char *value = getenv(name);
    return value ? (OSStatus)strtol(value, NULL, 10) : errSecSuccess;
}
static void trace(const char *event, int value) {
    const char *path = getenv("FIXTURE_TRACE");
    if (!path) abort();
    FILE *file = fopen(path, "a");
    if (!file) abort();
    fprintf(file, "%s:%d\n", event, value);
    fclose(file);
}
static OSStatus fixture_get(Boolean *allowed) {
    interaction = getenv("FIXTURE_ORIGINAL") &&
                  strcmp(getenv("FIXTURE_ORIGINAL"), "0") != 0;
    *allowed = interaction;
    trace("get", interaction);
    return configured("FIXTURE_GET_STATUS");
}
static OSStatus fixture_set(Boolean allowed) {
    interaction = allowed;
    trace("set", allowed);
    return configured(set_calls++ == 0 ? "FIXTURE_SET_STATUS" :
                                        "FIXTURE_RESTORE_STATUS");
}
static OSStatus fixture_find(CFTypeRef keychain, UInt32 service_length,
                            const char *service, UInt32 account_length,
                            const char *account, UInt32 *length, void **data,
                            SecKeychainItemRef *item) {
    if (keychain || item || service_length != strlen("Yandex Safe Storage") ||
        memcmp(service, "Yandex Safe Storage", service_length) != 0 ||
        account_length != strlen("Yandex") ||
        memcmp(account, "Yandex", account_length) != 0) abort();
    trace("find", interaction);
    OSStatus status = configured("FIXTURE_FIND_STATUS");
    if (status == errSecSuccess || getenv("FIXTURE_ERROR_SECRET")) {
        static const char password[] = "synthetic safe storage password";
        *length = (UInt32)(sizeof(password) - 1);
        *data = malloc(*length);
        if (!*data) abort();
        memcpy(*data, password, *length);
    }
    return status;
}
static OSStatus fixture_free(SecKeychainAttributeList *attributes, void *data) {
    if (attributes) abort();
    for (size_t n = 0; n < strlen("synthetic safe storage password"); ++n)
        if (((unsigned char *)data)[n] != 0) abort();
    trace("free_zero", 1);
    free(data);
    return configured("FIXTURE_FREE_STATUS");
}
static int fixture_derive(CCPBKDFAlgorithm algorithm, const char *password,
                          size_t length, const uint8_t *salt, size_t salt_length,
                          CCPseudoRandomAlgorithm prf, unsigned int rounds,
                          uint8_t *key, size_t key_length) {
    trace("derive", 1);
    if (getenv("FIXTURE_DERIVE_FAIL")) return -1;
    return CCKeyDerivationPBKDF(algorithm, password, length, salt, salt_length,
                               prf, rounds, key, key_length);
}
#define SecKeychainGetUserInteractionAllowed fixture_get
#define SecKeychainSetUserInteractionAllowed fixture_set
#define SecKeychainFindGenericPassword fixture_find
#define SecKeychainItemFreeContent fixture_free
#define CCKeyDerivationPBKDF fixture_derive
#include "SOURCE_PATH"
'''


@unittest.skipUnless(sys.platform == "darwin", "macOS Security/CommonCrypto required")
class NativeKeychainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="browser-keychain-tests-")
        cls.directory = Path(cls.temporary.name)
        cls.binary = cls.directory / "synthetic-keychain"
        fixture = cls.directory / "fixture.c"
        fixture.write_text(FIXTURE.replace("SOURCE_PATH", str(SOURCE)))
        result = subprocess.run([
            "xcrun", "clang", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
            "-Wno-deprecated-declarations", str(fixture), "-framework", "Security",
            "-framework", "CoreFoundation", "-o", str(cls.binary),
        ], capture_output=True)
        if result.returncode:
            raise AssertionError(result.stderr.decode())

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def setUp(self):
        self.trace = self.directory / "trace.txt"
        self.trace.unlink(missing_ok=True)

    def run_helper(self, *arguments, variables=None, **kwargs):
        environment = {
            name: value for name, value in os.environ.items()
            if not name.startswith("FIXTURE_")
        }
        environment["FIXTURE_TRACE"] = str(self.trace)
        environment.update(variables or {})
        result = subprocess.run(
            [str(self.binary), *map(str, arguments)], env=environment,
            capture_output=True, timeout=10, **kwargs,
        )
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)
        self.assertNotIn(KEY, result.stdout + result.stderr)
        return result

    def events(self):
        return self.trace.read_text().splitlines() if self.trace.exists() else []

    def key_result(self, *, variables=None, broken=False):
        reader, writer = os.pipe()
        try:
            if broken:
                os.close(reader)
                reader = None
            result = self.run_helper(
                "--key-fd", writer, variables=variables, pass_fds=(writer,),
            )
            os.close(writer)
            writer = None
            key = os.read(reader, 1024) if reader is not None else b""
            return result, key
        finally:
            if reader is not None:
                os.close(reader)
            if writer is not None:
                os.close(writer)

    def assert_error(self, result, error, *, status=-50, code=1, interactive=False):
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(json.loads(result.stderr), {
            "ok": False, "error": error, "osstatus": status,
            "noninteractive": not interactive,
        })

    def test_real_commoncrypto_key_uses_dedicated_pipe_and_restores_flag(self):
        result, key = self.key_result(variables={"FIXTURE_ORIGINAL": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"")
        self.assertEqual(key, KEY)
        self.assertEqual(self.events(), [
            "get:1", "set:0", "find:0", "derive:1", "free_zero:1", "set:1",
        ])

    def test_probe_reads_then_wipes_without_derivation_or_interactive_fallback(self):
        result = self.run_helper("--probe", variables={"FIXTURE_ORIGINAL": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(json.loads(result.stdout), {
            "ok": True, "osstatus": 0, "noninteractive": True,
        })
        self.assertEqual(self.events(), [
            "get:1", "set:0", "find:0", "free_zero:1", "set:1",
        ])

    def test_authorize_allows_only_explicit_prompt_and_restores_original(self):
        result = self.run_helper("--authorize", variables={"FIXTURE_ORIGINAL": "0"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "ok": True, "osstatus": 0, "noninteractive": False,
        })
        self.assertEqual(self.events(), [
            "get:0", "set:1", "find:1", "free_zero:1", "set:0",
        ])

    def test_denial_never_falls_back_and_restores_then_fails(self):
        result, key = self.key_result(variables={
            "FIXTURE_ORIGINAL": "1", "FIXTURE_FIND_STATUS": "-25308",
        })
        self.assert_error(result, "keychain_read_failed", status=-25308)
        self.assertEqual(key, b"")
        self.assertEqual(self.events(), ["get:1", "set:0", "find:0", "set:1"])

    def test_read_error_still_wipes_any_returned_secret(self):
        result = self.run_helper("--probe", variables={
            "FIXTURE_FIND_STATUS": "-25293", "FIXTURE_ERROR_SECRET": "1",
        })
        self.assert_error(result, "keychain_read_failed", status=-25293)
        self.assertIn("free_zero:1", self.events())
        self.assertEqual(self.events()[-1], "set:0")

    def test_interaction_get_failure_stops_before_read(self):
        result = self.run_helper("--probe", variables={"FIXTURE_GET_STATUS": "-50"})
        self.assert_error(result, "interaction_read_failed")
        self.assertEqual(self.events(), ["get:0"])

    def test_interaction_set_failure_still_restores_without_read(self):
        result = self.run_helper("--probe", variables={
            "FIXTURE_ORIGINAL": "1", "FIXTURE_SET_STATUS": "-50",
        })
        self.assert_error(result, "interaction_set_failed")
        self.assertEqual(self.events(), ["get:1", "set:0", "set:1"])

    def test_restore_failure_prevents_key_delivery(self):
        result, key = self.key_result(variables={"FIXTURE_RESTORE_STATUS": "-50"})
        self.assert_error(result, "interaction_restore_failed")
        self.assertEqual(key, b"")
        self.assertIn("free_zero:1", self.events())

    def test_free_failure_prevents_key_delivery_and_restores(self):
        result, key = self.key_result(variables={"FIXTURE_FREE_STATUS": "-50"})
        self.assert_error(result, "keychain_free_failed")
        self.assertEqual(key, b"")
        self.assertEqual(self.events()[-1], "set:0")

    def test_derivation_failure_wipes_secret_and_restores(self):
        result, key = self.key_result(variables={"FIXTURE_DERIVE_FAIL": "1"})
        self.assert_error(result, "derivation_failed", status=-26275)
        self.assertEqual(key, b"")
        self.assertEqual(self.events()[-2:], ["free_zero:1", "set:0"])

    def test_broken_pipe_returns_fixed_error_without_sigpipe_termination(self):
        result, _ = self.key_result(broken=True)
        self.assert_error(result, "pipe_write_failed", status=-36)
        self.assertEqual(self.events()[-1], "set:0")

    def test_help_and_bad_arguments_do_not_call_keychain(self):
        result = self.run_helper("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"--authorize", result.stdout)
        self.assertEqual(self.events(), [])
        for args in ((), ("--unknown",), ("--authorize", "extra"),
                     ("--probe", "--authorize"), ("--key-fd",)):
            with self.subTest(args=args):
                result = self.run_helper(*args)
                self.assert_error(result, "invalid_arguments", code=2)
                self.assertEqual(self.events(), [])

    def test_invalid_fd_and_standard_streams_rejected_before_keychain(self):
        for fd in ("", "0", "1", "2", "-3", "+3", "3x", " 3", "999999999999999999"):
            with self.subTest(fd=fd):
                result = self.run_helper("--key-fd", fd)
                self.assert_error(result, "invalid_fd", code=2)
                self.assertEqual(self.events(), [])
        reader, writer = os.pipe()
        os.close(writer)
        try:
            result = self.run_helper("--key-fd", writer)
            self.assert_error(result, "invalid_fd", code=2)
            result = self.run_helper("--key-fd", reader, pass_fds=(reader,))
            self.assert_error(result, "invalid_fd", code=2)
        finally:
            os.close(reader)
        self.assertEqual(self.events(), [])

    def test_regular_file_and_tty_rejected_before_keychain(self):
        with tempfile.TemporaryFile() as file:
            result = self.run_helper("--key-fd", file.fileno(), pass_fds=(file.fileno(),))
            self.assert_error(result, "invalid_fd", code=2)
            file.seek(0)
            self.assertEqual(file.read(), b"")
        master, slave = pty.openpty()
        try:
            # Open the terminal write-only, so O_ACCMODE is not the reason.
            fd = os.open(os.ttyname(slave), os.O_WRONLY | os.O_NOCTTY)
            try:
                result = self.run_helper("--key-fd", fd, pass_fds=(fd,))
                self.assert_error(result, "invalid_fd", code=2)
            finally:
                os.close(fd)
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(self.events(), [])

    def test_stdout_and_stderr_aliases_rejected_before_keychain(self):
        for stream in ("stdout", "stderr"):
            with self.subTest(stream=stream):
                reader, writer = os.pipe()
                environment = dict(os.environ, FIXTURE_TRACE=str(self.trace))
                try:
                    result = subprocess.run(
                        [str(self.binary), "--key-fd", str(writer)],
                        env=environment, pass_fds=(writer,), timeout=10,
                        stdout=writer if stream == "stdout" else subprocess.PIPE,
                        stderr=writer if stream == "stderr" else subprocess.PIPE,
                    )
                    os.close(writer)
                    writer = None
                    captured = os.read(reader, 1024)
                    if stream == "stdout":
                        self.assertEqual(captured, b"")
                        error = result.stderr
                    else:
                        self.assertEqual(result.stdout, b"")
                        error = captured
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(json.loads(error)["error"], "invalid_fd")
                    self.assertEqual(self.events(), [])
                finally:
                    os.close(reader)
                    if writer is not None:
                        os.close(writer)

    def test_signed_build_is_verified_and_identical_build_preserves_inode(self):
        destination = self.directory / "signed-helper"
        command = [sys.executable, str(BUILD), "--destination", str(destination)]
        subprocess.run(command, check=True, capture_output=True, timeout=30)
        before = destination.stat()
        subprocess.run([
            "/usr/bin/codesign", "--verify", "--strict", str(destination),
        ], check=True, capture_output=True)
        metadata = subprocess.run([
            "/usr/bin/codesign", "-d", "--verbose=4", str(destination),
        ], check=True, capture_output=True)
        self.assertIn(b"Identifier=local.matvey.browser-session-keychain", metadata.stderr)
        self.assertEqual(before.st_mode & 0o777, 0o700)
        subprocess.run(command, check=True, capture_output=True, timeout=30)
        after = destination.stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns),
                         (after.st_ino, after.st_mtime_ns))
        # --help on the actual signed production source is safe and never reads
        # Keychain; successful compilation alone would miss argument handling.
        result = subprocess.run([str(destination), "--help"], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"--key-fd", result.stdout)


if __name__ == "__main__":
    unittest.main()
