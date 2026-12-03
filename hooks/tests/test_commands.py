#!/usr/bin/env python3
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from helpers.commands import command_fingerprint, command_words
from helpers.config import runtime_environment


class CommandFingerprintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="command-fingerprint-"))
        self.checker = self.tmp / "checker"
        self.checker.write_text("#!/bin/sh\nexit 0\n")
        self.checker.chmod(0o755)
        self.environment = runtime_environment({"PATH": "/usr/bin:/bin"})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_absolute_binary_replacement_changes_digest_with_same_size_and_mtime(self):
        before = command_fingerprint([str(self.checker)], self.tmp, self.environment)
        stamp = self.checker.stat().st_mtime_ns
        self.checker.write_text("#!/bin/sh\nexit 1\n")
        os.utime(self.checker, ns=(stamp, stamp))
        after = command_fingerprint([str(self.checker)], self.tmp, self.environment)
        self.assertNotEqual(before["digest"], after["digest"])
        self.assertEqual(before["executables"][0]["mode"], 0o755)

    def test_compound_commands_and_prepare_list_discover_each_executable(self):
        commands = [f"FOO=1 {self.checker} && /usr/bin/true", f"{self.checker} --prepare"]
        result = command_fingerprint(commands, self.tmp, self.environment)
        self.assertEqual(command_words(commands[0]), [str(self.checker), "/usr/bin/true"])
        self.assertEqual([item["token"] for item in result["executables"]],
                         [str(self.checker), "/usr/bin/true", str(self.checker)])


if __name__ == "__main__":
    unittest.main()
