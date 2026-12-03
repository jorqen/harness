"""Exercise actual discovery and filesystem coverage without product side effects."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'workspace-map'


class WorkspaceMapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='workspace map ')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.agents = self.base / 'agents'
        self.agents.mkdir()
        (self.agents / 'AGENTS.md').write_text('# Shared rules\n')
        self.root = self.base / 'workspace'
        self.root.mkdir()
        (self.root / 'AGENTS.md').write_text('# Workspace\n')

    def git(self, cwd, *args):
        environment = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        return subprocess.run(['/usr/bin/git', '-C', str(cwd), *args], env=environment,
                              check=True, capture_output=True, text=True)

    def repo(self, name='company/repo'):
        repo = self.root / name
        repo.mkdir(parents=True)
        self.git(repo, 'init', '--initial-branch=main')
        return repo

    def call(self, command, cwd=None, expected=0):
        result = subprocess.run([str(SCRIPT), command, '--cwd', str(cwd or self.root),
                                 '--agents-home', str(self.agents), '--json'], capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def test_show_uses_real_instruction_chain_and_does_not_execute_commands(self):
        repo = self.repo()
        company = repo.parent / 'AGENTS.md'
        company.write_text('# Company\n')
        (repo / 'AGENTS.md').write_text('# Repo\n')
        nested = repo / 'src'
        nested.mkdir()
        (nested / 'AGENTS.md').write_text('# Narrow scope\n')
        sentinel = repo / 'must-not-exist'
        (self.agents / 'gates.json').write_text(json.dumps({'gates': {str(repo): {
            'kind': 'git', 'command': f'touch {sentinel}', 'timeout': 1}}}))
        before = sorted(str(p) for p in self.root.rglob('*'))
        report = self.call('show', nested)
        expected = [self.agents / 'AGENTS.md', self.root / 'AGENTS.md', company,
                    repo / 'AGENTS.md', nested / 'AGENTS.md']
        self.assertEqual(report['instructions'], [str(p) for p in expected])
        self.assertEqual(report['gate']['command'], f'touch {sentinel}')
        self.assertFalse(sentinel.exists())
        self.assertEqual(before, sorted(str(p) for p in self.root.rglob('*')))

    def test_show_has_no_memory_contract_and_does_not_create_indexes(self):
        repo = self.repo()
        (repo / 'AGENTS.md').write_text('# Repo\n')
        home = self.base / 'user-home'
        home.mkdir()
        native = home / '.agents/projects' / str(repo).replace('/', '-').replace('.', '-') / 'memory/MEMORY.md'
        local = repo / '.agents/memory/MEMORY.md'
        for present in (False, True):
            if present:
                for path in (native, local):
                    path.parent.mkdir(parents=True)
                    path.write_text('LEGACY-MEMORY-SENTINEL\n')
            for json_output in (False, True):
                with self.subTest(present=present, json_output=json_output):
                    argv = [str(SCRIPT), 'show', '--cwd', str(repo), '--agents-home', str(self.agents)]
                    result = subprocess.run(argv + (['--json'] if json_output else []),
                                            env=dict(os.environ, HOME=str(home)), capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertNotIn('Memory index:', result.stdout)
                    self.assertNotIn('memory_dir', result.stdout)
                    self.assertNotIn('LEGACY-MEMORY-SENTINEL', result.stdout)
                    self.assertEqual(native.exists(), present)
                    self.assertEqual(local.exists(), present)

    def test_missing_and_empty_repo_instructions_fail_then_recover(self):
        repo = self.repo()
        broken = self.call('audit', expected=1)
        self.assertTrue(any(str(repo / 'AGENTS.md') in error for error in broken['errors']))
        (repo / 'AGENTS.md').write_text(' \n')
        empty = self.call('audit', expected=1)
        self.assertTrue(any('Empty instruction' in error for error in empty['errors']))
        (repo / 'AGENTS.md').write_text('# Repo\n')
        self.assertFalse(self.call('audit')['errors'])

    def test_empty_global_and_project_rules_are_reported_by_show(self):
        (self.agents / 'AGENTS.md').write_text('')
        self.assertTrue(self.call('show', expected=1)['errors'])
        (self.agents / 'AGENTS.md').write_text('# Core\n')
        (self.root / 'AGENTS.md').write_text('')
        self.assertTrue(self.call('show', expected=1)['errors'])

    def test_nested_workspace_finds_its_profile_but_not_across_git_or_excludes(self):
        company = self.root / 'company'
        nested = company / 'docs/topic'
        nested.mkdir(parents=True)
        (company / 'AGENTS.md').write_text('# Company\n')
        (self.agents / 'gates.json').write_text(json.dumps({'gates': {
            str(self.root): {'kind': 'workspace', 'command': 'root-check', 'exclude': ['company']},
            str(company): {'kind': 'workspace', 'command': 'company-check', 'exclude': ['uncovered']},
        }}))
        report = self.call('show', nested)
        self.assertEqual(report['gate_root'], str(company))
        self.assertEqual(report['gate']['command'], 'company-check')
        excluded = company / 'uncovered'
        excluded.mkdir()
        self.assertIsNone(self.call('show', excluded)['gate'])
        repo = self.repo('company/product')
        (repo / 'AGENTS.md').write_text('# Product\n')
        self.assertIsNone(self.call('show', repo)['gate'])

    def test_source_file_index_is_bounded_and_keeps_source_models_visible(self):
        models = self.root / 'models'
        models.mkdir()
        (models / 'AGENTS.md').write_text('# Models\n')
        for number in range(45):
            (models / f'model_{number:02}.py').write_text('')
        report = self.call('show', models)
        self.assertEqual(report['source_file_count'], 45)
        self.assertEqual(len(report['source_files']), 40)
        self.assertIn('model_00.py', report['source_files'])
        self.assertTrue(any(item['name'] == 'models/' for item in self.call('show')['children']))

    def test_audit_tracks_new_directories_and_does_not_follow_links_or_private_data(self):
        before = self.call('audit')
        nested = self.root / 'source/new module'
        nested.mkdir(parents=True)
        (self.root / 'loop').symlink_to(self.root, target_is_directory=True)
        (self.root / '.auth/private').mkdir(parents=True)
        (self.root / '.auth/private/AGENTS.md').write_text('')
        after = self.call('audit')
        self.assertEqual(after['directories'], before['directories'] + 2)
        self.assertEqual(after['directories'], after['covered_directories'])
        self.assertIn(str(self.root / 'loop'), after['skipped'])
        self.assertIn(str(self.root / '.auth'), after['skipped'])

    def test_reference_subtree_has_an_explicit_owner_without_per_exercise_files(self):
        repo = self.repo('reference/upstream')
        (repo.parent / 'AGENTS.md').write_text('# Reference\n<!-- workspace-map: reference -->\n')
        report = self.call('audit')
        boundary = next(item for item in report['boundaries'] if item['path'] == str(repo))
        self.assertEqual(boundary['kind'], 'reference')
        self.assertEqual(boundary['instruction'], str(repo.parent / 'AGENTS.md'))

    def test_instruction_symlink_uses_loader_scope_and_nonempty_guards(self):
        repo = self.repo()
        target = repo / 'docs/instructions.md'
        target.parent.mkdir()
        target.write_text('# Local canonical instruction\n')
        link = repo / 'AGENTS.md'
        link.symlink_to('docs/instructions.md')
        self.assertFalse(self.call('show', repo)['errors'])
        self.assertFalse(self.call('audit')['errors'])
        target.write_text(' \n')
        self.assertTrue(self.call('show', repo, expected=1)['errors'])
        self.assertTrue(self.call('audit', expected=1)['errors'])
        outside = self.base / 'outside.md'
        outside.write_text('# Wrong scope\n')
        link.unlink()
        link.symlink_to(outside)
        self.assertTrue(self.call('show', repo, expected=1)['errors'])
        self.assertTrue(self.call('audit', expected=1)['errors'])

    def test_external_worktree_uses_active_instructions_and_canonical_company(self):
        repo = self.repo()
        (repo.parent / 'AGENTS.md').write_text('# Company\n')
        (repo / 'AGENTS.md').write_text('# Main\n')
        self.git(repo, 'add', 'AGENTS.md')
        self.git(repo, '-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid',
                 'commit', '-m', 'fixture')
        worktree = self.base / 'external tree'
        self.git(repo, 'worktree', 'add', '-b', 'fixture', str(worktree))
        (worktree / 'AGENTS.md').write_text('# Active worktree\n')
        (self.agents / 'gates.json').write_text(json.dumps({'gates': {
            str(repo): {'kind': 'git', 'command': 'check-active-tree'},
        }}))
        report = self.call('show', worktree)
        self.assertIn(str(repo.parent / 'AGENTS.md'), report['instructions'])
        self.assertIn(str(worktree / 'AGENTS.md'), report['instructions'])
        self.assertNotIn(str(repo / 'AGENTS.md'), report['instructions'])
        self.assertEqual(report['context']['canonical_root'], str(repo))
        self.assertEqual(report['gate_root'], str(worktree))
        self.assertEqual(report['gate_profile_root'], str(repo))

    def test_audit_skips_ignored_checkouts_but_checks_unignored_repositories(self):
        repo = self.repo()
        (repo / 'AGENTS.md').write_text('# Product\n')
        (repo / '.gitignore').write_text('/generated cache/\n')
        ignored = self.repo('company/repo/generated cache/old snapshot')
        (ignored / 'AGENTS.MD').write_text('# Old runtime instructions\n')
        report = self.call('audit')
        self.assertIn(str(repo / 'generated cache'), report['skipped'])
        self.assertNotIn(str(ignored), [item['path'] for item in report['boundaries']])
        live = self.repo('company/repo/live source/new repo')
        report = self.call('audit', expected=1)
        self.assertTrue(any(str(live / 'AGENTS.md') in error for error in report['errors']))

    def test_audit_keeps_tracked_sources_matching_ignore_patterns(self):
        repo = self.repo()
        (repo / 'AGENTS.md').write_text('# Product\n')
        tracked = repo / 'tracked source'
        tracked.mkdir()
        (tracked / 'AGENTS.md').write_text(' \n')
        self.git(repo, 'add', 'tracked source/AGENTS.md')
        (repo / '.gitignore').write_text('/tracked source/\n')
        report = self.call('audit', expected=1)
        self.assertTrue(any(f'Empty instruction: {tracked / "AGENTS.md"}' == error
                            for error in report['errors']))
        self.assertNotIn(str(tracked), report['skipped'])

    def test_explicit_audit_of_an_ignored_checkout_checks_that_root(self):
        repo = self.repo()
        (repo / 'AGENTS.md').write_text('# Product\n')
        (repo / '.gitignore').write_text('/generated cache/\n')
        ignored = self.repo('company/repo/generated cache/requested snapshot')
        report = self.call('audit', ignored, expected=1)
        self.assertTrue(any(str(ignored / 'AGENTS.md') in error for error in report['errors']))
        self.assertEqual(report['boundaries'][0]['path'], str(ignored))

    def test_git_exclusion_error_is_reported_and_does_not_hide_source_coverage(self):
        repo = self.repo()
        (repo / 'AGENTS.md').write_text('# Product\n')
        (repo / '.git/index').write_bytes(b'broken git index')
        nested = self.repo('company/repo/live source/new repo')
        report = self.call('audit', expected=1)
        self.assertTrue(any('Git exclusions' in error for error in report['errors']))
        self.assertTrue(any(str(nested / 'AGENTS.md') in error for error in report['errors']))

    def test_missing_directory_is_an_explicit_failure(self):
        result = subprocess.run([str(SCRIPT), 'audit', '--cwd', str(self.root / 'missing')],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('workspace-map:', result.stderr)
