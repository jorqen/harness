import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HOOKS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOOKS))
spec = importlib.util.spec_from_file_location('project_tool_check', HOOKS / 'project-tool-check.py')
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
from helpers import config
from helpers.config import ConfigurationError, load_registry


class ProjectToolChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project with spaces'
        self.root.mkdir()
        subprocess.run(['/usr/bin/git', 'init', '-q', str(self.root)], check=True)
        self.script = self.root / '.agents/hooks/existing-check'
        self.script.parent.mkdir(parents=True)
        self.script.write_text('#!/usr/bin/python3\nimport json,pathlib,sys\np=json.load(sys.stdin)\npathlib.Path("observed.json").write_text(json.dumps({"cwd":p["cwd"],"input":p["tool_input"]}))\nsys.exit(3 if p["tool_input"].get("command")=="deny" else 0)\n')
        self.script.chmod(0o755)
        self.registry = Path(self.temp.name) / 'gates.json'
        self.profile = {'kind': 'git', 'command': 'true', 'timeout': 1,
                        'pre_tool_check': {'path': '.agents/hooks/existing-check', 'timeout': 2}}
        self.write_registry()

    def write_registry(self):
        self.registry.write_text(json.dumps({'version': 2, 'gates': {str(self.root): self.profile}}))

    def test_existing_check_receives_effective_worktree_cwd_and_literal_command(self):
        nested = self.root / 'nested'; nested.mkdir()
        payload = {'cwd': self.temp.name, 'tool_input': {'workdir': str(nested), 'command': 'echo $(literal)'}}
        self.assertEqual(check.run(payload, self.registry), 0)
        observed = json.loads((self.root / 'observed.json').read_text())
        self.assertEqual(observed['cwd'], str(nested.resolve()))
        self.assertEqual(observed['input']['command'], 'echo $(literal)')
        self.assertEqual(check.run({'cwd': str(self.root), 'tool_input': {'command': 'deny'}}, self.registry), 2)

    def test_relative_workdir_is_resolved_without_auth_or_session_payload_access(self):
        nested = self.root / 'nested'; nested.mkdir()
        payload = {'cwd': str(self.root), 'session_id': {'unexpected': 'value'},
                   'auth': {'must_not': 'be read'},
                   'tool_input': {'workdir': 'nested', 'command': 'literal'}}
        self.assertEqual(check.run(payload, self.registry), 0)
        observed = json.loads((self.root / 'observed.json').read_text())
        self.assertEqual(observed['cwd'], str(nested.resolve()))
        (self.root / 'observed.json').unlink()
        malformed = {'cwd': str(self.root), 'session_id': {'auth': 'unread'}, 'tool_input': []}
        with self.assertRaisesRegex(ValueError, 'invalid tool hook payload'):
            check.run(malformed, self.registry)
        self.assertFalse((self.root / 'observed.json').exists())

    def test_timeout_kills_the_entire_project_check_process_group(self):
        orphan_marker = self.root / 'orphan-marker'
        self.script.write_text(
            '#!/usr/bin/python3\n'
            'import subprocess, sys, time\n'
            'subprocess.Popen(["/usr/bin/python3", "-c", '
            '"import pathlib,sys,time; time.sleep(2); pathlib.Path(sys.argv[1]).write_text(\\\"orphan\\\")", '
            f'"{orphan_marker}"])\n'
            'time.sleep(30)\n'
        )
        self.profile['pre_tool_check']['timeout'] = 1
        self.write_registry()

        with self.assertRaises(subprocess.TimeoutExpired):
            check.run({'cwd': str(self.root), 'tool_input': {'command': 'slow'}}, self.registry)
        time.sleep(1.5)
        self.assertFalse(orphan_marker.exists(), 'timeout must kill the child process together with its check')

    def test_unregistered_repository_does_not_run_an_arbitrary_local_hook(self):
        other = Path(self.temp.name) / 'other'; other.mkdir()
        subprocess.run(['/usr/bin/git', 'init', '-q', str(other)], check=True)
        self.assertEqual(check.run({'cwd': str(other), 'tool_input': {'command': 'deny'}}, self.registry), 0)
        self.assertFalse((self.root / 'observed.json').exists())

    def test_missing_registered_check_and_escape_are_explicit_errors(self):
        self.script.unlink()
        payload = {'cwd': str(self.root), 'tool_input': {'command': 'anything'}}
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            check.run(payload, self.registry)
        self.script.symlink_to('/usr/bin/true')
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            check.run(payload, self.registry)

    def test_canonical_home_commit_check_runs_after_repository_bridge_removal(self):
        self.script.unlink()
        self.profile['pre_tool_check']['path'] = str(Path.home() / '.agents/hooks/commit/pre-commit-check.sh')
        self.write_registry()
        payload = {'cwd': str(self.root), 'tool_input': {'command': 'echo harmless'}}
        self.assertEqual(check.run(payload, self.registry), 0)
        with patch.object(check.os, 'access', return_value=False):
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                check.run(payload, self.registry)

    def test_copied_runner_keeps_the_installed_home_hook_identity(self):
        self.profile['pre_tool_check']['path'] = str(Path.home() / '.agents/hooks/commit/pre-commit-check.sh')
        self.write_registry()
        copied_config = Path(self.temp.name) / 'copy/hooks/helpers/config.py'
        with patch.object(config, '__file__', str(copied_config)):
            self.assertIn(str(self.root.resolve()), load_registry(self.registry)['gates'])

    def test_canonical_home_path_cannot_be_redirected_by_a_symlink(self):
        target = Path.home() / '.agents/hooks/commit/pre-commit-check.sh'
        self.profile['pre_tool_check']['path'] = str(target)
        self.write_registry()
        original = Path.resolve
        def redirected(path, *args, **kwargs):
            return Path('/bin/true') if path == target else original(path, *args, **kwargs)
        with patch.object(Path, 'resolve', redirected):
            with self.assertRaises(ConfigurationError):
                load_registry(self.registry)

    def test_absolute_noncanonical_check_is_rejected_even_inside_the_repository(self):
        self.profile['pre_tool_check']['path'] = str(self.script)
        self.write_registry()
        with self.assertRaises(ConfigurationError):
            load_registry(self.registry)

    def test_registry_rejects_unsafe_or_incomplete_hook_configuration(self):
        for bad in ({'path': '../elsewhere', 'timeout': 1}, {'path': '.agents/check'},
                    {'path': '.agents/check', 'timeout': True}, {'path': '/bin/true', 'timeout': 1},
                    {'path': str(Path.home() / '.agents/hooks/commit/../commit/pre-commit-check.sh'), 'timeout': 1}):
            self.profile['pre_tool_check'] = bad; self.write_registry()
            with self.assertRaises(ConfigurationError):
                load_registry(self.registry)


if __name__ == '__main__':
    unittest.main()
