"""Real checks, isolated Git modes and failure handling without persistent task state."""
import concurrent.futures
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import tempfile
import time
import unittest

HOOKS = Path(__file__).resolve().parents[1]


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='stateless-gate-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / 'repo with spaces'
        self.root.mkdir()
        self.registry = self.base / 'gates.json'
        self.counter = self.base / 'counter'
        self.state = self.base / 'forbidden-state'
        self.env = dict(os.environ, AGENTS_GATES=str(self.registry), AGENTS_STATE_ROOT=str(self.state),
                        AGENTS_SNAPSHOT_STORE=str(self.state / 'snapshots'),
                        AGENTS_RESOURCE_LOCK_ROOT=str(self.state / 'locks'),
                        PATH='/usr/bin:/bin:/usr/sbin:/sbin', PYTHONDONTWRITEBYTECODE='1')
        self.git('init', '-q')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'user.name', 'Fixture')
        self.write('input', 'good\n')
        self.git('add', 'input')
        self.git('commit', '-qm', 'fixture')
        self.profile('test "$(cat input)" = good')

    def git(self, *args):
        return subprocess.run(['/usr/bin/git', '-C', str(self.root), *args], env=self.env,
                              capture_output=True, check=True).stdout

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def profile(self, command, **extra):
        entry = dict(kind='git', command=command, timeout=10, **extra)
        self.registry.write_text(json.dumps({'version': 2, 'gates': {str(self.root): entry}}))

    def command(self, mode='working', *extra):
        return ['/usr/bin/python3', str(HOOKS / 'gate.py'), 'run', '--root', str(self.root), '--mode', mode, *extra]

    def call(self, mode='working', *extra):
        process = subprocess.run(self.command(mode, *extra), env=self.env, capture_output=True, text=True)
        self.assertTrue(process.stdout, process.stderr)
        result = json.loads(process.stdout)
        self.assertEqual(process.returncode, 0 if result['status'] == 'passed' else 2, (result, process.stderr))
        self.assertFalse(self.state.exists())
        self.last_stderr = process.stderr
        return result

    def test_working_runs_directly_and_every_invocation_runs_again(self):
        self.profile('printf "%s\\n" "$PWD" >> ' + shlex.quote(str(self.counter)))
        for _ in range(2):
            self.assertEqual(self.call()['status'], 'passed')
        self.assertEqual(self.counter.read_text().splitlines(), [str(self.root)] * 2)

    def test_invalid_registry_never_falls_back_to_makefile(self):
        self.write('Makefile', 'check:\n\t@true\n')
        for value in ('{', '[]', '{"version":2,"gates":[]}'):
            self.registry.write_text(value)
            self.assertEqual(self.call()['status'], 'configuration_error')
        self.registry.unlink()
        self.assertEqual(self.call()['status'], 'configuration_error')

    def test_retired_commands_and_options_are_rejected_without_touching_state(self):
        for extra in (['status'], ['scope', 'add'], ['packet'], ['run', '--session', 'old'], ['run', '--stage', 'final']):
            done = subprocess.run(['/usr/bin/python3', str(HOOKS / 'gate.py'), *extra],
                                  env=self.env, capture_output=True, text=True)
            self.assertEqual(done.returncode, 2)
            self.assertFalse(self.state.exists())

    def test_unknown_project_fallback_and_not_configured_are_distinct(self):
        self.registry.write_text('{"version":2,"gates":{}}')
        self.assertEqual(self.call()['status'], 'not_configured')
        self.write('Makefile', 'check:\n\t@true\n')
        self.assertEqual(self.call()['status'], 'passed')

    def test_staged_failure_cannot_be_hidden_by_good_working_copy(self):
        self.write('input', 'bad\n')
        self.git('add', 'input')
        self.write('input', 'good\n')
        before = self.git('diff', '--cached', '--binary')
        head = self.git('rev-parse', 'HEAD')
        self.assertEqual(self.call()['status'], 'passed')
        self.assertEqual(self.call('staged')['status'], 'failed')
        self.assertEqual(self.call('head')['status'], 'passed')
        self.assertEqual(self.git('diff', '--cached', '--binary'), before)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual((self.root / 'input').read_text(), 'good\n')

    def test_unborn_staged_snapshot_is_checked(self):
        self.root = self.base / 'unborn'
        self.root.mkdir()
        self.git('init', '-q')
        self.write('input', 'bad\n')
        self.git('add', 'input')
        self.profile('test "$(cat input)" = good')
        self.assertEqual(self.call('staged')['status'], 'failed')

    def test_temp_copies_and_lint_caches_are_removed_on_success_and_failure(self):
        for mode in ('working', 'staged', 'head'):
            for succeeds in (True, False):
                self.profile('printf "%s\\n%s\\n" "$PWD" "$GOLANGCI_LINT_CACHE" > ' +
                             shlex.quote(str(self.counter)) + '; ' + ('true' if succeeds else 'false'))
                self.assertEqual(self.call(mode)['status'], 'passed' if succeeds else 'failed')
                directory, cache = map(Path, self.counter.read_text().splitlines())
                self.assertFalse(cache.exists())
                if mode == 'working':
                    self.assertEqual(directory, self.root)
                else:
                    self.assertFalse(directory.exists())
                    self.assertFalse(directory.parent.exists())

    def test_stdout_and_stderr_diagnostics_go_to_task_output_without_log_archives(self):
        self.profile('echo EARLY; echo DIAGNOSTIC >&2; false')
        self.assertEqual(self.call()['status'], 'failed')
        self.assertIn('EARLY', self.last_stderr)
        self.assertIn('DIAGNOSTIC', self.last_stderr)

    def test_source_and_selected_copy_mutations_are_stale(self):
        self.profile('echo altered > input')
        self.assertEqual(self.call()['status'], 'stale')
        self.write('input', 'good\n')
        self.profile('echo altered > input; git add input')
        before = self.git('diff', '--cached', '--binary')
        self.assertEqual(self.call('staged')['status'], 'stale')
        self.assertEqual(self.git('diff', '--cached', '--binary'), before)
        self.assertEqual((self.root / 'input').read_text(), 'good\n')
        self.profile('echo unexpected > another-input')
        self.assertEqual(self.call()['status'], 'stale')

    def test_staged_deletion_and_directory_to_file_match_selected_index(self):
        self.write('nested/file', 'old\n')
        self.git('add', 'nested/file')
        self.git('commit', '-qm', 'nested')
        self.git('rm', '-r', 'nested')
        self.write('nested', 'replacement\n')
        self.git('add', 'nested')
        self.profile('test -f nested && test "$(cat nested)" = replacement')
        self.assertEqual(self.call('staged')['status'], 'passed')

    def test_unicode_and_newline_paths_keep_actual_content(self):
        name = 'кириллица space\nline'
        self.write(name, 'good')
        self.git('add', name)
        self.profile('test "$(cat ' + shlex.quote(name) + ')" = good')
        self.assertEqual(self.call('staged')['status'], 'passed')
        self.write(name, 'bad')
        self.assertEqual(self.call()['status'], 'failed')

    def test_shared_required_optional_mutable_paths_and_exclusions(self):
        self.write('.venv/data', 'required\n')
        self.write('target/result', 'old\n')
        self.write('excluded/secret', 'excluded\n')
        self.git('add', '.venv/data', 'target/result', 'excluded/secret')
        self.profile('test "$(cat .venv/data)" = required && test ! -e excluded && '
                     'test ! -e optional && echo built > target/result',
                     shared_paths=['.venv', 'target'], mutable_paths=['target'],
                     optional_shared_paths=['optional'], exclude=['excluded'])
        self.assertEqual(self.call('staged')['status'], 'passed')
        self.assertEqual((self.root / 'target/result').read_text(), 'built\n')
        self.write('optional/probe', 'present\n')
        self.profile('test "$(cat optional/probe)" = present', optional_shared_paths=['optional'])
        self.assertEqual(self.call('staged')['status'], 'passed')
        self.profile('true', shared_paths=['missing'])
        self.assertEqual(self.call()['status'], 'check_error')

    def test_shared_installation_changes_are_stale_but_tool_caches_are_allowed(self):
        self.write('node_modules/example/package.json', '{"version":"1"}\n')
        self.profile('mkdir -p node_modules/.vite; echo cache > node_modules/.vite/cache', shared_paths=['node_modules'])
        self.assertEqual(self.call('staged')['status'], 'passed')
        self.profile('echo changed > node_modules/example/package.json', shared_paths=['node_modules'])
        self.assertEqual(self.call('staged')['status'], 'stale')

    def test_external_link_requires_declared_dependency(self):
        external = self.base / 'external'
        external.write_text('good\n')
        (self.root / 'link').symlink_to(external)
        self.git('add', 'link')
        self.profile('test "$(cat link)" = good')
        self.assertEqual(self.call('staged')['status'], 'check_error')
        self.profile('test "$(cat link)" = good', dependencies=[str(external)])
        self.assertEqual(self.call('staged')['status'], 'passed')
        self.profile('echo changed > ' + shlex.quote(str(external)), dependencies=[str(external)])
        self.assertEqual(self.call('staged')['status'], 'stale')

    def test_git_whitespace_checks_use_the_requested_comparison(self):
        self.profile('true')
        self.write('input', 'bad whitespace \n')
        self.git('add', 'input')
        self.write('input', 'good\n')
        self.assertEqual(self.call()['status'], 'passed')
        self.assertEqual(self.call('staged')['status'], 'failed')
        self.git('commit', '-qm', 'whitespace')
        self.assertEqual(self.call('head')['status'], 'failed')

    def test_unknown_addon_never_runs_and_required_addon_failure_is_reported(self):
        self.profile('echo main >> ' + shlex.quote(str(self.counter)),
                     addons={'race': {'command': 'echo RACE >&2; false', 'timeout': 5}})
        self.assertEqual(self.call('working', '--addon', 'unknown')['status'], 'configuration_error')
        self.assertFalse(self.counter.exists())
        self.assertEqual(self.call('working', '--addon', 'race')['status'], 'failed')
        self.assertIn('RACE', self.last_stderr)

    def test_profile_changes_during_a_check_cannot_produce_a_pass(self):
        replacement = json.dumps({'version': 2, 'gates': {str(self.root):
            {'kind': 'git', 'command': 'false', 'timeout': 10}}})
        self.profile('printf %s ' + shlex.quote(replacement) + ' > ' + shlex.quote(str(self.registry)))
        self.assertEqual(self.call()['status'], 'stale')

    def test_prepare_runs_before_product_command(self):
        prepared = self.base / 'prepared'
        self.profile('test -f ' + shlex.quote(str(prepared)), prepare='touch ' + shlex.quote(str(prepared)))
        result = self.call('staged')
        self.assertEqual(result['status'], 'passed', result)
        self.assertEqual([step['name'] for step in result['results'][0]['steps']], ['git-diff', 'prepare', 'check'])

    def test_resource_checks_serialize_without_lock_files_or_coalescing(self):
        lock = self.base / 'product-busy'
        self.profile('mkdir ' + shlex.quote(str(lock)) + ' || exit 1; sleep 0.15; echo run >> ' +
                     shlex.quote(str(self.counter)) + '; rmdir ' + shlex.quote(str(lock)), resource='shared-product')
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda _: self.call(), range(4)))
        self.assertEqual([item['status'] for item in results], ['passed'] * 4, results)
        self.assertEqual(self.counter.read_text(), 'run\n' * 4)

    def test_later_root_mutation_invalidates_earlier_result_and_files_modes_stay_working(self):
        other = self.base / 'files'
        other.mkdir()
        self.registry.write_text(json.dumps({'version': 2, 'gates': {
            str(self.root): {'kind': 'git', 'command': 'true', 'timeout': 5},
            str(other): {'kind': 'files', 'command': 'echo changed > ' + shlex.quote(str(self.root / 'input')), 'timeout': 5}}}))
        result = self.call('working', '--root', str(other))
        self.assertEqual(result['status'], 'stale', result)
        self.assertEqual(result['results'][0]['status'], 'stale')
        self.assertEqual(result['results'][1]['status'], 'passed')
        self.registry.write_text(json.dumps({'version': 2, 'gates': {
            str(other): {'kind': 'files', 'command': 'true', 'timeout': 5}}}))
        self.root = other
        self.assertEqual(self.call('staged')['results'][0]['mode'], 'working')

    def test_ambient_git_index_cannot_redirect_the_check(self):
        foreign_index = self.base / 'foreign-index'
        foreign_index.write_bytes(b'not an index')
        self.env['GIT_INDEX_FILE'] = str(foreign_index)
        self.env['GIT_DIR'] = str(self.base / 'not-git')
        self.assertEqual(self.call('staged')['status'], 'passed')
        self.assertEqual(foreign_index.read_bytes(), b'not an index')

    def test_timeout_kills_descendants_and_removes_temporary_copy(self):
        escaped = self.base / 'escaped'
        self.profile('printf "%s\\n" "$PWD" > ' + shlex.quote(str(self.counter)) + '; echo FIRST; '
                     '(trap "" TERM; sleep 2; echo escaped > ' + shlex.quote(str(escaped)) + ') & sleep 10')
        data = json.loads(self.registry.read_text())
        data['gates'][str(self.root)]['timeout'] = 1
        self.registry.write_text(json.dumps(data))
        result = self.call('staged')
        self.assertEqual(result['status'], 'timed_out', result)
        self.assertIn('FIRST', self.last_stderr)
        directory = Path(self.counter.read_text().strip())
        self.assertFalse(directory.parent.exists())
        time.sleep(2.1)
        self.assertFalse(escaped.exists())

    def test_cancellation_kills_descendants_and_cleans_up(self):
        escaped = self.base / 'escaped'
        self.profile('printf "%s\\n" "$PWD" > ' + shlex.quote(str(self.counter)) + '; '
                     '(trap "" TERM; sleep 2; echo escaped > ' + shlex.quote(str(escaped)) + ') & sleep 10')
        process = subprocess.Popen(self.command('staged'), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for _ in range(100):
            if self.counter.exists():
                break
            time.sleep(0.03)
        self.assertTrue(self.counter.exists())
        directory = Path(self.counter.read_text().strip())
        process.send_signal(signal.SIGTERM)
        out, err = process.communicate(timeout=5)
        self.assertEqual(json.loads(out)['status'], 'failed', (out, err))
        self.assertFalse(directory.parent.exists())
        time.sleep(2.1)
        self.assertFalse(escaped.exists())
        self.assertFalse(self.state.exists())
