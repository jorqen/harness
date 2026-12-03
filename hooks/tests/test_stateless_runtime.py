"""Fresh process tests: normal reads and checks never create a persistent store."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

AGENTS = Path(__file__).resolve().parents[2]


class StatelessRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='stateless-runtime-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.home = self.base / 'home'
        self.agents = self.home / '.agents'
        self.agents.mkdir(parents=True)
        (self.agents / 'hooks').symlink_to(AGENTS / 'hooks')
        (self.agents / 'bin').symlink_to(AGENTS / 'bin')
        (self.agents / 'AGENTS.md').write_text('# Global\n')
        self.repo = self.home / 'project'
        self.repo.mkdir()
        self.env = dict(HOME=str(self.home), PATH='/usr/bin:/bin:/usr/sbin:/sbin',
                        AGENTS_HOME=str(self.agents), AGENTS_GATES=str(self.agents / 'gates.json'),
                        AGENTS_STATE_ROOT=str(self.agents / 'state/review'),
                        AGENTS_SNAPSHOT_STORE=str(self.agents / 'state/snapshots'),
                        AGENTS_SKILL_STATE_ROOT=str(self.agents / 'state/project-skills'),
                        PYTHONDONTWRITEBYTECODE='1')
        subprocess.run(['/usr/bin/git', 'init', '-q', str(self.repo)], check=True, env=self.env)
        (self.repo / 'input').write_text('good\n')
        subprocess.run(['/usr/bin/git', '-C', str(self.repo), 'add', 'input'], check=True, env=self.env)
        subprocess.run(['/usr/bin/git', '-C', str(self.repo), '-c', 'user.name=Fixture',
                        '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'fixture'],
                       check=True, env=self.env)
        (self.agents / 'gates.json').write_text(json.dumps({'version': 2, 'gates': {
            str(self.repo): {'kind': 'git', 'command': 'test "$(cat input)" = good', 'timeout': 10}}}))

    def run_process(self, argv, payload=None):
        process = subprocess.run(argv, input=json.dumps(payload) if payload is not None else None,
                                 cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        return process

    def assert_no_store(self):
        self.assertFalse((self.agents / 'state').exists())
        self.assertFalse((self.home / '.cache').exists())

    def test_hook_lifecycles_do_not_create_any_state(self):
        for script in ('session-start.sh', 'subagent-start.sh'):
            for source in ('startup', 'resume', 'compact'):
                self.run_process([str(AGENTS / 'hooks' / script)],
                                 {'cwd': str(self.repo), 'source': source, 'session_id': 'fresh-fixture'})
        self.assert_no_store()

    def test_resolve_reads_skill_without_persisting_identity(self):
        package = self.repo / '.agents/skills/example'
        package.mkdir(parents=True)
        (package / 'SKILL.md').write_text('---\nname: example\ndescription: Fixture skill\n---\n# Body\n')
        argv = [str(AGENTS / 'bin/project-skills')]
        record = json.loads(self.run_process(argv + ['catalog', '--cwd', str(self.repo)]).stdout)
        self.env['KIMI_SESSION_ID'] = 'native-session'
        self.run_process(argv + ['resolve', '--cwd', str(self.repo), '--id', record['skills'][0]['id']])
        self.assert_no_store()

    def test_health_does_not_create_a_cache(self):
        self.run_process(['/usr/bin/python3', str(AGENTS / 'hooks/health.py'), 'check',
                          '--agents-home', str(self.agents), '--registry', str(self.agents / 'gates.json'),
                          '--root', str(self.repo), '--no-connections'])
        self.assert_no_store()

    def test_each_gate_invocation_runs_and_leaves_no_archive(self):
        counter = self.base / 'count'
        (self.agents / 'gates.json').write_text(json.dumps({'version': 2, 'gates': {
            str(self.repo): {'kind': 'git', 'command': 'echo run >> ' + str(counter), 'timeout': 10}}}))
        argv = ['/usr/bin/python3', str(AGENTS / 'hooks/gate.py'), 'run', '--root', str(self.repo)]
        self.run_process(argv)
        self.run_process(argv)
        self.assertEqual(counter.read_text(), 'run\nrun\n')
        self.assert_no_store()
