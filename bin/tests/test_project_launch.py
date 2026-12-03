"""Contract tests for the project-local foreground launch CLI."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "project-launch"


class ProjectLaunchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="project launch ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "project with spaces"
        self.root.mkdir()
        self.root = self.root.resolve()
        subprocess.run(["/usr/bin/git", "init", "--initial-branch=main", str(self.root)], check=True,
                       text=True, capture_output=True)
        self.nested = self.root / "nested"
        self.nested.mkdir()

    def write_config(self, root=None, data=None):
        root = root or self.root
        folder = root / ".agents"
        folder.mkdir(exist_ok=True)
        (folder / "launch.json").write_text(json.dumps(data if data is not None else {
            "version": 1,
            "servers": [{"name": "site", "command": ["python3", "-V"], "url": "http://127.0.0.1:8123"}],
        }), encoding="utf-8")

    def call(self, *arguments):
        return subprocess.run([str(SCRIPT), *arguments], text=True, capture_output=True)

    def test_list_is_read_only_and_reports_the_active_root(self):
        before = sorted(path.relative_to(self.root).as_posix() for path in self.root.rglob("*"))
        result = self.call("list", "--cwd", str(self.nested))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"active_root": str(self.root), "services": []})
        after = sorted(path.relative_to(self.root).as_posix() for path in self.root.rglob("*"))
        self.assertEqual(after, before)

    def test_list_returns_service_records(self):
        self.write_config()
        result = self.call("list", "--cwd", str(self.nested))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["services"][0]["url"], "http://127.0.0.1:8123")

    def test_run_preserves_argv_and_active_worktree_cwd_without_a_shell(self):
        capture = self.root / "capture.py"
        capture.write_text(
            "#!/opt/homebrew/bin/python3\nimport json, os, sys\n"
            "Path = __import__('pathlib').Path\nPath('result.json').write_text(json.dumps({'cwd': os.getcwd(), 'argv': sys.argv[1:]}))\n",
            encoding="utf-8",
        )
        capture.chmod(0o755)
        output = self.root / "result.json"
        values = ["space value", "$(not-a-command)", ";touch no"]
        self.write_config(data={"version": 1, "servers": [{
            "name": "capture", "command": ["./capture.py", *values], "url": "http://127.0.0.1:8124",
        }]})
        result = self.call("run", "--cwd", str(self.nested), "--name", "capture")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(output.read_text()), {"cwd": str(self.root), "argv": values})
        self.assertFalse((self.root / "no").exists())

    def test_worktree_uses_its_own_launch_configuration(self):
        worktree = (Path(self.temporary.name) / "worktree").resolve()
        subprocess.run(["/usr/bin/git", "-C", str(self.root), "config", "user.email", "tests@example.invalid"], check=True)
        subprocess.run(["/usr/bin/git", "-C", str(self.root), "config", "user.name", "Test"], check=True)
        (self.root / "tracked").write_text("x")
        subprocess.run(["/usr/bin/git", "-C", str(self.root), "add", "tracked"], check=True)
        subprocess.run(["/usr/bin/git", "-C", str(self.root), "commit", "-m", "initial"], check=True, capture_output=True)
        subprocess.run(["/usr/bin/git", "-C", str(self.root), "worktree", "add", "-b", "child", str(worktree)], check=True, capture_output=True)
        self.write_config(data={"version": 1, "servers": [{"name": "main", "command": ["python3", "-V"], "url": "http://127.0.0.1:8125"}]})
        self.write_config(worktree, {"version": 1, "servers": [{"name": "child", "command": ["python3", "-V"], "url": "http://127.0.0.1:8126"}]})
        result = self.call("list", "--cwd", str(worktree))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"active_root": str(worktree), "services": [{"name": "child", "command": ["python3", "-V"], "url": "http://127.0.0.1:8126"}]})

    def test_invalid_config_and_unavailable_executable_are_explicit_errors(self):
        self.write_config(data={"version": 2, "servers": []})
        invalid = self.call("list", "--cwd", str(self.root))
        self.assertEqual(invalid.returncode, 2)
        self.assertIn("unsupported version", invalid.stderr)
        self.write_config(data={"version": 1, "servers": [{"name": "missing", "command": ["not-present-launch-test"], "url": "http://127.0.0.1:8127"}]})
        missing = self.call("list", "--cwd", str(self.root))
        self.assertEqual(missing.returncode, 2)
        self.assertIn("executable is unavailable", missing.stderr)

    def test_duplicate_names_and_unknown_service_are_explicit_errors(self):
        self.write_config(data={"version": 1, "servers": [
            {"name": "same", "command": ["python3"], "url": "http://127.0.0.1:8128"},
            {"name": "same", "command": ["python3"], "url": "http://127.0.0.1:8129"},
        ]})
        duplicate = self.call("list", "--cwd", str(self.root))
        self.assertEqual(duplicate.returncode, 2)
        self.assertIn("duplicate server name", duplicate.stderr)
        self.write_config()
        unknown = self.call("run", "--cwd", str(self.root), "--name", "unknown")
        self.assertEqual(unknown.returncode, 2)
        self.assertIn("unknown service", unknown.stderr)

    def test_unknown_schema_and_unsupported_command_values_are_rejected(self):
        cases = {
            "unknown field": {"version": 1, "servers": [], "extra": True},
            "string command": {"version": 1, "servers": [{"name": "bad", "command": "python3", "url": "http://127.0.0.1:8130"}]},
            "empty argument": {"version": 1, "servers": [{"name": "bad", "command": ["python3", ""], "url": "http://127.0.0.1:8131"}]},
        }
        for name, data in cases.items():
            with self.subTest(name=name):
                self.write_config(data=data)
                result = self.call("list", "--cwd", str(self.root))
                self.assertEqual(result.returncode, 2)
                self.assertIn("project-launch:", result.stderr)

    def test_validate_reads_an_arbitrary_config_without_git_or_executable_checks(self):
        directory = Path(self.temporary.name) / "plain"
        directory.mkdir()
        config = directory / "launch.json"
        config.write_text(json.dumps({"version": 1, "servers": [{
            "name": "later", "command": ["not-present-launch-test"], "url": "http://127.0.0.1:8132",
        }]}))
        valid = self.call("validate", "--config", str(config))
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertEqual(json.loads(valid.stdout), {"errors": []})
        config.write_text("{ invalid")
        invalid = self.call("validate", "--config", str(config))
        self.assertEqual(invalid.returncode, 1)
        report = json.loads(invalid.stdout)
        self.assertEqual(len(report["errors"]), 1)

    def test_duplicate_json_keys_are_rejected_by_validate_and_list(self):
        folder = self.root / ".agents"
        folder.mkdir()
        config = folder / "launch.json"
        config.write_text('{"version": 1, "version": 1, "servers": []}')
        validated = self.call("validate", "--config", str(config))
        self.assertEqual(validated.returncode, 1)
        self.assertIn("duplicate JSON object key", json.loads(validated.stdout)["errors"][0])
        listed = self.call("list", "--cwd", str(self.root))
        self.assertEqual(listed.returncode, 2)
        self.assertIn("duplicate JSON object key", listed.stderr)

    def test_list_rejects_broken_and_external_launch_config_symlinks(self):
        folder = self.root / ".agents"
        folder.mkdir()
        link = folder / "launch.json"
        link.symlink_to(self.root / "missing.json")
        broken = self.call("list", "--cwd", str(self.root))
        self.assertEqual(broken.returncode, 2)
        self.assertIn("broken launch configuration symlink", broken.stderr)
        link.unlink()

        foreign = Path(self.temporary.name) / "other repository"
        foreign.mkdir()
        subprocess.run(["/usr/bin/git", "init", "--initial-branch=main", str(foreign)], check=True,
                       text=True, capture_output=True)
        foreign_config = foreign / ".agents" / "launch.json"
        foreign_config.parent.mkdir()
        foreign_config.write_text(json.dumps({"version": 1, "servers": []}))
        subprocess.run(["/usr/bin/git", "-C", str(self.root), "config", "user.email", "tests@example.invalid"], check=True)
        subprocess.run(["/usr/bin/git", "-C", str(self.root), "config", "user.name", "Test"], check=True)
        (self.root / "tracked").write_text("x")
        subprocess.run(["/usr/bin/git", "-C", str(self.root), "add", "tracked"], check=True)
        subprocess.run(["/usr/bin/git", "-C", str(self.root), "commit", "-m", "initial"], check=True, capture_output=True)
        worktree = (Path(self.temporary.name) / "linked worktree").resolve()
        subprocess.run(["/usr/bin/git", "-C", str(self.root), "worktree", "add", "-b", "linked", str(worktree)], check=True, capture_output=True)
        worktree_link = worktree / ".agents" / "launch.json"
        worktree_link.parent.mkdir()
        worktree_link.symlink_to(foreign_config)
        external = self.call("list", "--cwd", str(worktree))
        self.assertEqual(external.returncode, 2)
        self.assertIn("escapes active root", external.stderr)


if __name__ == "__main__":
    unittest.main()
