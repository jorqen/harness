"""Read-only lifecycle context: fresh metadata without task state or restored bodies."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HOOKS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOOKS))
import context_session


class ContextSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='context-session-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.company = self.base / 'company'
        self.company.mkdir()
        self.agents_home = self.base / 'agents-home'
        self.agents_home.mkdir()
        (self.agents_home / 'AGENTS.md').write_text('GLOBAL-RULE\n')

    def repository(self, name='repo'):
        root = self.company / name
        root.mkdir()
        subprocess.run(['/usr/bin/git', 'init', '-q', str(root)], check=True)
        (root / 'tracked').write_text('tracked\n')
        subprocess.run(['/usr/bin/git', '-C', str(root), 'add', 'tracked'], check=True)
        subprocess.run(['/usr/bin/git', '-C', str(root), '-c', 'user.name=Fixture',
                        '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'fixture'], check=True)
        return root

    def render(self, root):
        return context_session.render_context(root, agents_home=self.agents_home)

    def test_missing_cwd_reports_the_original_failure(self):
        missing = self.base / 'removed'
        text, errors = self.render(missing)
        self.assertTrue(errors)
        self.assertIn('cwd is not a directory', text)
        self.assertIn(str(missing), text)

    def test_instruction_routes_cover_nested_cwd_without_bodies_or_neighbors(self):
        repo = self.repository()
        nested, sibling = repo / 'nested', repo / 'sibling'
        nested.mkdir()
        sibling.mkdir()
        expected = [self.company / 'AGENTS.md', repo / 'AGENTS.md', nested / 'AGENTS.md']
        for path in [*expected, sibling / 'AGENTS.md']:
            path.write_text('RULE-BODY: ' + str(path))
        text, errors = self.render(nested)
        self.assertEqual(errors, [])
        for path in expected:
            self.assertEqual(text.splitlines().count('- ' + str(path)), 1)
        self.assertNotIn(str(self.agents_home / 'AGENTS.md'), text)
        self.assertNotIn(str(sibling / 'AGENTS.md'), text)
        self.assertNotIn('RULE-BODY', text)
        self.assertIn('пути не означают загрузку', text)
        self.assertIn('прочитай отсутствующие', text)

    def test_global_instruction_is_native_only_even_inside_agents_home(self):
        text, errors = self.render(self.agents_home)
        self.assertEqual(errors, [])
        self.assertNotIn(str(self.agents_home / 'AGENTS.md'), text)
        self.assertNotIn('GLOBAL-RULE', text)
        self.assertNotIn('Применимые инструкции:', text)

    def test_current_catalog_never_reads_memory_or_restores_skill_bodies(self):
        repo = self.repository()
        package = repo / '.agents/skills/active'
        package.mkdir(parents=True)
        entry = package / 'SKILL.md'
        entry.write_text('---\nname: active\ndescription: Original skill\n---\n# PRIVATE-BODY\n')
        home = self.base / 'home'
        native = home / '.agents/projects' / str(repo).replace('/', '-').replace('.', '-') / 'memory/MEMORY.md'
        local = repo / '.agents/memory/MEMORY.md'
        for path in (native, local):
            path.parent.mkdir(parents=True)
            path.write_text('MEMORY-SENTINEL\n')
        original = Path.read_text

        def guarded(path, *args, **kwargs):
            self.assertNotIn(path, (native, local))
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, 'home', return_value=home), mock.patch.object(Path, 'read_text', guarded):
            text, errors = self.render(repo)
            self.assertEqual(errors, [])
            self.assertIn('Original skill', text)
            self.assertNotIn('PRIVATE-BODY', text)
            self.assertNotIn('MEMORY', text)
            entry.write_text('---\nname: active\ndescription: Changed skill\n---\n# NEW-BODY\n')
            changed, errors = self.render(repo)
            self.assertEqual(errors, [])
            self.assertIn('Changed skill', changed)
            self.assertNotIn('Original skill', changed)
            self.assertNotIn('NEW-BODY', changed)
        self.assertFalse((self.agents_home / 'state').exists())
        self.assertTrue(native.exists() and local.exists())

    def test_fresh_subagent_output_contains_routes_and_catalog(self):
        repo = self.repository()
        (repo / 'AGENTS.md').write_text('PROJECT-BODY\n')
        package = repo / '.agents/skills/active'
        package.mkdir(parents=True)
        (package / 'SKILL.md').write_text('---\nname: active\ndescription: Fixture skill\n---\n# SKILL-BODY\n')
        for source in ('startup', 'resume', 'compact'):
            process = subprocess.run(['/opt/homebrew/bin/python3', str(HOOKS / 'context_session.py'),
                                      '--agents-home', str(self.agents_home), '--subagent'],
                                     input=json.dumps({'cwd': str(repo), 'source': source, 'session_id': 'native-id'}),
                                     env={'HOME': str(self.base), 'PATH': '/usr/bin:/bin', 'PYTHONDONTWRITEBYTECODE': '1'},
                                     capture_output=True, text=True)
            self.assertEqual(process.returncode, 0, process.stderr)
            event = json.loads(process.stdout)['hookSpecificOutput']
            self.assertEqual(event['hookEventName'], 'SubagentStart')
            text = event['additionalContext']
            self.assertIn('- ' + str(repo / 'AGENTS.md'), text)
            self.assertIn('"name": "active"', text)
            for absent in ('PROJECT-BODY', 'SKILL-BODY', 'native-id', str(self.agents_home / 'AGENTS.md')):
                self.assertNotIn(absent, text)
            self.assertFalse((self.agents_home / 'state').exists())
