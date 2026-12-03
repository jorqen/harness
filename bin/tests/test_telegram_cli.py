"""Contract tests for the shared Telegram CLI."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


HOME = Path.home()
SCRIPT = HOME / ".agents" / "telegram" / "tg.py"
GLOBAL_COMMAND = HOME / ".local" / "bin" / "tg"
SHEBANG = "#!/Users/matvey/.agents/telegram/venv/bin/python3"


class TelegramCliTests(unittest.TestCase):
    def call(self, home, *arguments):
        environment = os.environ.copy()
        environment["HOME"] = str(home)
        return subprocess.run(
            [str(SCRIPT), *arguments],
            text=True,
            capture_output=True,
            env=environment,
        )

    def test_global_command_targets_the_shared_cli(self):
        self.assertTrue(SCRIPT.is_file(), SCRIPT)
        self.assertEqual(SCRIPT.read_text(encoding="utf-8").splitlines()[0], SHEBANG)
        self.assertEqual(GLOBAL_COMMAND.resolve(), SCRIPT)

    def test_help_preserves_the_existing_commands(self):
        with tempfile.TemporaryDirectory(prefix="telegram cli ") as directory:
            result = self.call(directory, "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for command in ("sessions", "dialogs", "history", "dump", "send"):
            self.assertIn(command, result.stdout)

    def test_sessions_uses_the_private_bridge_directory(self):
        with tempfile.TemporaryDirectory(prefix="telegram cli ") as directory:
            home = Path(directory)
            sessions = home / ".tg-bridge" / "sessions"
            sessions.mkdir(parents=True)
            (sessions / "test.session").touch()
            result = self.call(home, "sessions")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "test.session")

    def test_missing_sessions_is_an_explicit_error(self):
        with tempfile.TemporaryDirectory(prefix="telegram cli ") as directory:
            result = self.call(directory, "sessions")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("нет сессий", result.stderr)


if __name__ == "__main__":
    unittest.main()
