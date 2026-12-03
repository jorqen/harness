"""Opt-in document index contracts exercised through structural health."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import health


MARKER = '<!-- docs-index: recursive -->\n'


class DocumentIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='document-index-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.agents = self.tmp / 'agents'
        self.agents.mkdir()
        (self.agents / 'bin').symlink_to(Path.home() / '.agents/bin')
        self.home = self.tmp / 'home'
        self.home.mkdir()
        self.root = self.tmp / 'repo'
        self.root.mkdir()
        self.registry = self.tmp / 'gates.json'
        self.registry.write_text(json.dumps({'version': 2, 'gates': {
            str(self.root): {'kind': 'git', 'command': 'true', 'timeout': 1},
        }}))
        home_patch = mock.patch.object(health.Path, 'home', return_value=self.home)
        home_patch.start()
        self.addCleanup(home_patch.stop)

    def write(self, relative, content, root=None):
        path = (root or self.root) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
        return path

    def check(self, snapshot=None):
        return health.check(self.agents, self.registry, root=self.root, content_root=snapshot,
                            connections=False)

    def assert_orphan(self, result, document, index='docs/README.md'):
        self.assertEqual(result['status'], 'failed', result)
        self.assertTrue(any(error['path'] == str(self.root / document)
                            and str(self.root / index) in error['message']
                            and 'unreachable' in error['message'] for error in result['errors']), result)

    def test_agents_index_requires_routes_only_after_explicit_marker(self):
        index = self.write('docs/AGENTS.md', '# Instructions and index\n')
        self.write('docs/guide.md', '# Guide\n')
        self.write('docs/new.md', '# New\n')
        self.assertEqual(self.check()['status'], 'passed')
        index.write_text(MARKER + '[guide](guide.md)\n')
        self.assert_orphan(self.check(), 'docs/new.md', 'docs/AGENTS.md')
        index.write_text(MARKER + '[guide](guide.md)\n[new](new.md)\n')
        result = self.check()
        self.assertEqual(result['status'], 'passed', result)

    def test_agents_index_is_a_skill_collection_service_file(self):
        self.write('.agents/skills/AGENTS.md', MARKER + '# Skill catalog\n')
        result = self.check()
        self.assertEqual(result['status'], 'passed', result)

    def test_new_orphan_changes_fingerprint_and_index_update_recovers(self):
        self.write('AGENTS.md', '[docs](docs/README.md)\n')
        index = self.write('docs/README.md', MARKER + '[guide](guide.md)\n')
        self.write('docs/guide.md', '# Guide\n')
        first = self.check()
        self.assertEqual(first['status'], 'passed', first)
        self.assertEqual(self.check()['fingerprint'], first['fingerprint'])
        self.assertFalse((self.agents / 'state').exists())
        self.write('docs/new-unlinked.md', '# New\n')
        orphan = self.check()
        self.assert_orphan(orphan, 'docs/new-unlinked.md')
        self.assertNotEqual(first['fingerprint'], orphan['fingerprint'])
        self.assertEqual(self.check()['status'], 'failed')
        index.write_text(MARKER + '[guide](guide.md)\n[new](new-unlinked.md)\n')
        fixed = self.check()
        self.assertEqual(fixed['status'], 'passed', fixed)
        self.assertNotEqual(fixed['fingerprint'], orphan['fingerprint'])

    def test_unlinked_index_is_opt_in_but_unmarked_readme_is_not_a_document_root(self):
        readme = self.write('docs/README.md', '[missing](missing.md)\n')
        self.write('docs/orphan.md', '# Orphan\n')
        before = self.check()
        self.assertEqual(before['status'], 'passed', before)
        self.assertEqual(before['documents'], 0)
        self.assertEqual(self.check()['fingerprint'], before['fingerprint'])
        readme.write_text(MARKER + '# Index\n')
        marked = self.check()
        self.assert_orphan(marked, 'docs/orphan.md')
        self.assertNotEqual(marked['fingerprint'], before['fingerprint'])
        readme.write_text('[missing](missing.md)\n')
        self.assertEqual(self.check()['status'], 'passed')

    def test_nested_indexes_reference_links_and_internal_chains_cover_documents(self):
        self.write('docs/README.md', MARKER + '[nested][next]\n\n[next]: nested/README.md\n')
        self.write('docs/nested/README.md', MARKER + '[guide](guide.md)\n')
        self.write('docs/nested/guide.md', '[details](details.md#details)\n')
        self.write('docs/nested/details.md', '# Details\n')
        self.assertEqual(self.check()['status'], 'passed')
        self.write('docs/nested/new.md', '# New\n')
        self.assert_orphan(self.check(), 'docs/nested/new.md', 'docs/nested/README.md')

    def test_external_branch_cannot_prove_index_coverage(self):
        self.write('docs/README.md', MARKER + '[outside](../outside.md)\n')
        self.write('outside.md', '[back](docs/orphan.md)\n')
        self.write('docs/orphan.md', '# Orphan\n')
        self.assert_orphan(self.check(), 'docs/orphan.md')

    def test_links_in_code_and_unused_definitions_do_not_prove_coverage(self):
        self.write('docs/README.md', MARKER + '```md\n[fenced](orphan.md)\n```\n'
                   '`[inline](orphan.md)`\n\n[unused]: orphan.md\n')
        self.write('docs/orphan.md', '# Orphan\n')
        self.assert_orphan(self.check(), 'docs/orphan.md')

    def test_marker_inside_code_fence_or_inline_code_does_not_opt_in(self):
        for name in ('AGENTS.md', 'README.md'):
            for example in ('```md\n' + MARKER + '```\n', '~~~\n' + MARKER + '~~~\n',
                            '`' + MARKER.strip() + '`\n'):
                with self.subTest(name=name, example=example):
                    self.write('docs/' + name, example)
                    self.write('docs/orphan.md', '# Orphan\n')
                    result = self.check()
                    self.assertEqual(result['status'], 'passed', result)

    def test_internal_file_aliases_are_deduplicated_and_external_aliases_need_no_entry(self):
        self.write('docs/README.md', MARKER + '[alias](alias.md)\n')
        self.write('docs/nested/guide.md', '# Guide\n[details](details.md)\n')
        self.write('docs/nested/details.md', '# Details\n')
        self.write('canonical.md', '# Canonical elsewhere\n')
        (self.root / 'docs/alias.md').symlink_to('nested/guide.md')
        (self.root / 'docs/another-alias.md').symlink_to('nested/guide.md')
        (self.root / 'docs/external.md').symlink_to('../canonical.md')
        result = self.check()
        self.assertEqual(result['status'], 'passed', result)
        self.write('docs/README.md', MARKER)
        self.assert_orphan(self.check(), 'docs/nested/guide.md')

    def test_skipped_directories_and_symlink_directories_are_not_indexed(self):
        self.write('docs/README.md', MARKER)
        for directory in ('history', 'artifacts', 'outputs', 'node_modules', 'state', '.auth', 'sessions'):
            self.write('docs/' + directory + '/unlinked.md', '[missing](missing.md)\n')
        self.write('outside/unlinked.md', '# Outside\n')
        (self.root / 'docs/linked-directory').symlink_to('../outside', target_is_directory=True)
        result = self.check()
        self.assertEqual(result['status'], 'passed', result)

    def test_private_and_outside_file_aliases_are_not_read(self):
        self.write('docs/README.md', MARKER)
        secret = self.write('.auth/secret.md', 'private fixture')
        outside = self.write('outside.md', 'private fixture', root=self.tmp)
        (self.root / 'docs/private.md').symlink_to('../.auth/secret.md')
        (self.root / 'docs/outside.md').symlink_to(outside)
        read_bytes, read_text = Path.read_bytes, Path.read_text

        def guard(original):
            def read(path, *args, **kwargs):
                if path.resolve() in {secret.resolve(), outside.resolve()}:
                    raise AssertionError('index discovery must not read alias targets outside its tree')
                return original(path, *args, **kwargs)
            return read

        with mock.patch.object(Path, 'read_bytes', guard(read_bytes)), \
                mock.patch.object(Path, 'read_text', guard(read_text)):
            result = self.check()
        self.assertEqual(result['status'], 'passed', result)

    def test_snapshot_uses_its_index_graph_and_file_inventory(self):
        self.write('docs/README.md', MARKER + '[guide](guide.md)\n[new](new.md)\n')
        self.write('docs/guide.md', '# Live guide\n')
        self.write('docs/new.md', '# Live new\n')
        snapshot = self.tmp / 'snapshot'
        self.write('docs/README.md', MARKER + '[guide](' + str(self.root / 'docs/guide.md') + ')\n', root=snapshot)
        self.write('docs/guide.md', '# Snapshot guide\n', root=snapshot)
        self.write('docs/new.md', '# Snapshot new\n', root=snapshot)
        self.assert_orphan(self.check(snapshot), 'docs/new.md')
        self.write('docs/guide.md', '[new](new.md)\n', root=snapshot)
        self.write('docs/live-only.md', '# Exists only in live\n')
        result = self.check(snapshot)
        self.assertEqual(result['status'], 'passed', result)

    def test_snapshot_file_aliases_follow_snapshot_content(self):
        self.write('docs/guide.md', '[live only](live-only.md)\n')
        snapshot = self.tmp / 'snapshot'
        self.write('docs/README.md', MARKER + '[alias](alias.md#guide)\n', root=snapshot)
        self.write('docs/guide.md', '# Guide\n', root=snapshot)
        (snapshot / 'docs/alias.md').symlink_to('guide.md')
        result = self.check(snapshot)
        self.assertEqual(result['status'], 'passed', result)

    def test_snapshot_absolute_alias_chain_never_reads_live_content(self):
        live = self.write('docs/guide.md', '# Live\n[missing](live-only.md)\n')
        self.write('docs/second.md', '# Another live file\n')
        snapshot = self.tmp / 'snapshot'
        self.write('docs/README.md', MARKER + '[alias](alias.md#guide)\n', root=snapshot)
        self.write('docs/guide.md', '# Guide\n', root=snapshot)
        (snapshot / 'docs/alias.md').symlink_to(self.root / 'docs/second.md')
        (snapshot / 'docs/second.md').symlink_to(self.root / 'docs/guide.md')
        read_bytes, read_text = Path.read_bytes, Path.read_text

        def guard(original):
            def read(path, *args, **kwargs):
                if self.root.resolve() in path.resolve().parents:
                    raise AssertionError('snapshot validation must not read live documents')
                return original(path, *args, **kwargs)
            return read

        with mock.patch.object(Path, 'read_bytes', guard(read_bytes)), \
                mock.patch.object(Path, 'read_text', guard(read_text)):
            result = self.check(snapshot)
            self.assertEqual(result['status'], 'passed', result)
            (snapshot / 'docs/guide.md').unlink()
            missing = self.check(snapshot)
        self.assertEqual(missing['status'], 'failed', missing)
        self.assertTrue(any('broken symbolic link' in error['message'] for error in missing['errors']), missing)
        self.assertTrue(live.is_file())

    def test_snapshot_declared_shared_dependencies_are_explicit_exceptions(self):
        import gate
        self.write('nested/AGENTS.md', '# Shared file\n[detail](detail.md#snapshot)\n')
        self.write('nested/detail.md', '# Live\n')
        self.write('shared/guide.md', '# Shared directory\n')
        self.write('optional.md', '# Optional\n')
        snapshot = self.tmp / 'snapshot'
        self.write('AGENTS.md', '[file](nested/AGENTS.md#shared-file)\n'
                   '[directory](shared/guide.md#shared-directory)\n[optional](optional.md#optional)\n', root=snapshot)
        self.write('nested/detail.md', '# Snapshot\n', root=snapshot)
        entry = {'kind': 'workspace', 'command': 'true', 'timeout': 1,
                 'shared_paths': ['nested/AGENTS.md', 'shared'],
                 'optional_shared_paths': ['optional.md', 'absent.md']}
        self.registry.write_text(json.dumps({'version': 2, 'gates': {str(self.root): entry}}))
        gate.link_dependencies(self.root, snapshot, entry)
        result = self.check(snapshot)
        self.assertEqual(result['status'], 'passed', result)
        (snapshot / 'nested/AGENTS.md').unlink()
        (snapshot / 'nested/AGENTS.md').symlink_to(self.root / 'nested/detail.md')
        mispointed = self.check(snapshot)
        self.assertEqual(mispointed['status'], 'failed', mispointed)
        self.assertTrue(any('shared dependency' in error['message'] for error in mispointed['errors']), mispointed)


if __name__ == '__main__':
    unittest.main()
