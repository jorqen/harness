"""Public health checks must detect removal of required client capabilities."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import health
from helpers.config import required_role_paths


class ClientContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='client-contract-')).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.agents = self.tmp / '.agents'
        self.agents.mkdir()
        (self.agents / 'bin').symlink_to(Path.home() / '.agents/bin')
        shutil.copytree(Path.home() / '.agents/config', self.agents / 'config',
                        ignore=shutil.ignore_patterns('*.md'))
        project_skill = self.agents / 'skills/project-skills/SKILL.md'
        project_skill.parent.mkdir(parents=True)
        project_skill.write_text('---\nname: project-skills\ndescription: Fixture skill\n---\n')
        self.home = self.tmp / 'home'
        self.home.mkdir()
        hooks = self.agents / 'hooks'
        hooks.mkdir()
        events = {}
        for event, command in health.config_validator().REQUIRED_COMMON_HOOKS.items():
            name = Path(command.strip('"')).name
            script = hooks / name
            script.write_text('#!/bin/sh\nexit 0\n')
            script.chmod(0o755)
            events[event] = [{'hooks': [{'type': 'command', 'command': command}]}]
            if event in health.config_validator().REQUIRED_COMMON_MATCHERS:
                events[event][0]['matcher'] = health.config_validator().REQUIRED_COMMON_MATCHERS[event]
        (hooks / 'hooks.json').write_text(json.dumps({'hooks': events}))
        self.registry = self.agents / 'gates.json'
        self.registry.write_text(json.dumps({'version': 2, 'gates': {
            str(self.agents): {'kind': 'files', 'command': 'true', 'timeout': 1}
        }}))
        (self.agents / 'AGENTS.md').write_text('# Fixture\n')
        subprocess.run(['/opt/homebrew/bin/python3', str(self.agents / 'bin/generate-clients'), '--write',
                        '--agents-home', str(self.agents)], check=True)

    def test_global_snapshot_health_requires_the_shared_kimi_reviewer(self):
        def check():
            with mock.patch.object(health.Path, 'home', return_value=self.home), \
                    mock.patch.object(health, 'tool_path', return_value='/usr/bin/python3'), \
                    mock.patch.dict(os.environ, {'HOME': str(self.tmp)}):
                return health.check(self.agents, self.registry, root=self.agents,
                                    content_root=self.agents, connections=False)

        good = check()
        self.assertEqual(good['status'], 'passed', good)
        relative = 'agents/kimi/reviewer.md'
        path = self.agents / relative
        original = path.read_text()
        path.unlink()
        missing = check()
        self.assertEqual(missing['status'], 'failed', missing)
        self.assertTrue(any('required shared role' in item['message'] for item in missing['errors']), missing)
        path.write_text(original)

    def test_optional_skill_adapter_keeps_the_full_skill_contract(self):
        optional = self.agents / 'optional-skills/fixture'
        optional.mkdir(parents=True)
        (optional / 'SKILL.md').write_text('---\nname: Bad_Name\ndescription: Fixture skill\nunexpected: true\n---\n')
        repo = self.tmp / 'repo'
        (repo / '.agents/skills').mkdir(parents=True)
        (repo / '.agents/skills/fixture').symlink_to(optional)
        with mock.patch.object(health.Path, 'home', return_value=self.home):
            result = health.check(self.agents, self.registry, root=repo, connections=False)
        self.assertEqual(result['status'], 'failed', result)
        self.assertTrue(any('skill validation failed' in item['message'] for item in result['errors']), result)
