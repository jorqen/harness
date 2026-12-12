"""Tests for portable Kimi Code settings installation and drift detection."""
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "sync-kimi-config"


class SyncKimiConfigTest(unittest.TestCase):
    def run_cli(self, mode, home):
        return subprocess.run(
            [str(SCRIPT), mode, "--kimi-home", str(home)],
            text=True, capture_output=True,
        )

    def test_write_then_check_preserves_existing_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "kimi-home"
            home.mkdir()
            (home / "config.toml").write_text(
                'default_model = "custom/model"\n'
                'builtin_product_skills = true\n'
                '[tools]\ndisabled = []\n'
                '[providers.custom]\napi_key = "secret-token"\n'
                '[models."custom/model"]\nprovider = "custom"\nmodel = "custom-model"\n'
                '[[hooks]]\nevent = "PreToolUse"\ncommand = "custom-hook"\n'
                '[[hooks]]\nevent = "PreToolUse"\ncommand = "$HOME/.kimi-code/hooks/corp-guard.py"\n',
                encoding="utf-8",
            )
            self.assertEqual(self.run_cli("--check", home).returncode, 1)
            written = self.run_cli("--write", home)
            self.assertEqual(written.returncode, 0, written.stderr)
            self.assertEqual(self.run_cli("--check", home).returncode, 0)
            data = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
            self.assertEqual(data["providers"]["custom"]["api_key"], "secret-token")
            self.assertEqual(data["models"]["custom/model"]["model"], "custom-model")
            self.assertEqual(data["default_model"], "custom/model")
            self.assertFalse(data["builtin_product_skills"])
            self.assertIn("AgentSwarm", data["tools"]["disabled"])
            commands = [h["command"] for h in data["hooks"]]
            self.assertIn("custom-hook", commands)
            self.assertIn("$HOME/.kimi-code/hooks/corp-guard.py", commands)
            self.assertIn("bash $HOME/.kimi-code/hooks/git-invariants.sh", commands)
            self.assertEqual(
                (home / "SYSTEM.md").read_bytes(),
                (SCRIPT.parents[1] / "config/kimi/SYSTEM.md").read_bytes(),
            )

    def test_write_into_empty_home_creates_valid_config(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "fresh"
            result = self.run_cli("--write", home)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.run_cli("--check", home).returncode, 0)
            data = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
            self.assertTrue(data["experimental"]["desktop"]["notify_user"])
            self.assertTrue(data["experimental"]["desktop"]["wait_for"])

    def test_stale_managed_hook_is_replaced_and_formatting_drift_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "kimi-home"
            self.assertEqual(self.run_cli("--write", home).returncode, 0)
            config = home / "config.toml"
            config.write_text(
                config.read_text(encoding="utf-8").replace(
                    "bash $HOME/.kimi-code/hooks/git-invariants.sh",
                    "/Users/old/.kimi-code/hooks/git-invariants.sh",
                ),
                encoding="utf-8",
            )
            self.assertEqual(self.run_cli("--check", home).returncode, 1)
            self.assertEqual(self.run_cli("--write", home).returncode, 0)
            self.assertEqual(self.run_cli("--check", home).returncode, 0)
            data = tomllib.loads(config.read_text(encoding="utf-8"))
            commands = [h["command"] for h in data["hooks"]]
            self.assertEqual(commands.count("bash $HOME/.kimi-code/hooks/git-invariants.sh"), 1)
            self.assertNotIn("/Users/old/.kimi-code/hooks/git-invariants.sh", commands)
            config.write_text(config.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            self.assertEqual(self.run_cli("--check", home).returncode, 1)

    def test_missing_system_md_is_reported_as_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "kimi-home"
            self.assertEqual(self.run_cli("--write", home).returncode, 0)
            (home / "SYSTEM.md").unlink()
            result = self.run_cli("--check", home)
            self.assertEqual(result.returncode, 1)
            self.assertIn("SYSTEM.md", result.stderr)


if __name__ == "__main__":
    unittest.main()
