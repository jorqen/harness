#!/usr/bin/env python3
"""Contract tests for the structural health checker and its cache."""
import concurrent.futures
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


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='health-'))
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
        (self.root / '.agents/skills').mkdir(parents=True)
        self.home_patch = mock.patch.object(health.Path, 'home', return_value=self.home)
        self.home_patch.start()
        self.addCleanup(self.home_patch.stop)

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
        return path

    def check(self):
        return health.check(self.agents, self.registry, root=self.root, connections=False)

    def inspect(self):
        return self.check()

    def error_messages(self, result):
        return [item['message'] for item in result['errors']]

    def snapshot_result(self, snapshot):
        return health.check(self.agents, self.registry, root=self.root, content_root=snapshot,
                            connections=False)

    def test_valid_markdown_links_imports_and_anchors_are_structural_inputs(self):
        self.write('docs/guide.md', '# Ready\n')
        self.write('docs/imported.md', '# Imported\n')
        self.write('AGENTS.md', '[guide](docs/guide.md#ready)\n')
        self.write('docs/import.md', '@docs/imported.md\n')
        result = self.inspect()
        self.assertEqual(result['status'], 'passed', result)
        self.assertEqual(result['documents'], 2)

    def test_native_old_memory_is_not_a_structural_input(self):
        self.write('AGENTS.md', '# Root\n')
        native = self.home / '.agents/projects' / str(self.root).replace('/', '-').replace('.', '-') / 'memory/MEMORY.md'
        native.parent.mkdir(parents=True)
        native.write_text('[obsolete](missing.md)\n')
        inventory = health.discover(self.agents, self.registry, root=self.root, connections=False)
        self.assertNotIn(str(native), inventory.inputs)
        self.assertNotIn(native, inventory.documents)
        before = self.inspect()
        self.assertEqual(before['status'], 'passed', before)
        native.write_text('[other legacy content](also-missing.md)\n')
        after = self.inspect()
        self.assertEqual(after['status'], 'passed', after)
        self.assertEqual(after['fingerprint'], before['fingerprint'])

    def test_thematic_product_memory_document_uses_normal_link_validation(self):
        self.write('AGENTS.md', '[Memory allocation](docs/memory-management.md#allocation)\n')
        document = self.write('docs/memory-management.md', '# Allocation\n')
        self.assertEqual(self.inspect()['status'], 'passed')
        document.write_text('# Allocation\n[broken](missing.md)\n')
        result = self.inspect()
        self.assertEqual(result['status'], 'failed', result)
        self.assertTrue(any(Path(item['path']).resolve() == document.resolve() for item in result['errors']), result)

    def test_invalid_markdown_link_import_and_anchor_fail_without_running_project_checks(self):
        counter = self.root / 'project-check-ran'
        self.write('Makefile', 'check:\n\t@touch ' + str(counter) + '\n')
        self.write('docs/present.md', '# Present\n')
        self.write('AGENTS.md', '[missing](docs/missing.md)\n[anchor](docs/present.md#absent)\n')
        self.write('docs/import.md', '@docs/no-import.md\n')
        result = self.inspect()
        self.assertEqual(result['status'], 'failed')
        self.assertGreaterEqual(len(result['errors']), 2, result)
        self.assertFalse(counter.exists())

    def test_new_skill_and_nested_agents_file_change_the_inventory_fingerprint(self):
        self.write('AGENTS.md', '# Root\n')
        before = self.inspect()
        self.write('.agents/skills/new/SKILL.md', '---\nname: new\ndescription: Fixture skill\n---\n# New skill\n')
        self.write('nested/AGENTS.md', '# Nested\n')
        after = self.inspect()
        self.assertEqual(before['status'], 'passed', before)
        self.assertEqual(after['status'], 'passed', after)
        self.assertNotEqual(before['fingerprint'], after['fingerprint'])
        self.assertGreater(after['documents'], before['documents'])

    def test_skill_metadata_uses_the_canonical_skill_contract(self):
        self.write('.agents/skills/bad/SKILL.md',
                   '---\nname: Bad_Name\ndescription: Fixture skill\nunexpected: true\n---\n')
        inventory = health.discover(self.agents, self.registry, root=self.root, connections=False)
        self.assertIn(str(self.agents / 'bin/project-skills'), inventory.inputs)
        self.assertIn('/opt/homebrew/bin/python3', inventory.inputs)
        result = health.inspect(inventory)
        self.assertEqual(result['status'], 'failed', result)
        self.assertTrue(any('skill validation failed' in message for message in self.error_messages(result)))

    def test_project_legacy_client_files_are_an_error(self):
        self.write('AGENTS.md', '# Canonical\n')
        self.write('.claude/skills/skill/SKILL.md', '# Legacy\n')
        result = self.inspect()
        self.assertEqual(result['status'], 'failed')
        self.assertTrue(any('forbids client-specific files' in message for message in self.error_messages(result)))

    def test_empty_instruction_is_an_error_and_invalidates_previous_pass(self):
        self.write('AGENTS.md', '# Applicable rules\n')
        self.assertEqual(self.check()['status'], 'passed')
        self.write('AGENTS.md', '  \n')
        broken = self.check()
        self.assertEqual(broken['status'], 'failed')
        self.assertIn('instruction file is empty', self.error_messages(broken))

    def test_empty_instruction_symlink_target_with_another_name_is_an_error(self):
        target = self.write('docs/instructions.md', '# Canonical\n')
        (self.root / 'AGENTS.md').symlink_to('docs/instructions.md')
        self.assertEqual(self.check()['status'], 'passed')
        target.write_text(' \n')
        broken = self.check()
        self.assertEqual(broken['status'], 'failed')
        self.assertIn('instruction file is empty', self.error_messages(broken))

    def test_nested_project_content_contract_allows_agents_and_rejects_client_entrypoints(self):
        self.write('nested/AGENTS.md', '# Nested\n')
        self.write('nested/.agents/skills/portable/SKILL.md',
                   '---\nname: portable\ndescription: Fixture skill\n---\n')
        self.assertEqual(self.inspect()['status'], 'passed')
        self.write('nested/AGENTS.MD', '# Legacy filename\n')
        self.write('nested/AGENTS.override.md', '# Override\n')
        (self.root / 'nested/.claude/skills').mkdir(parents=True)
        result = self.inspect()
        self.assertEqual(result['status'], 'failed', result)
        messages = self.error_messages(result)
        self.assertIn('project content contract permits only AGENTS.md', messages)
        self.assertGreaterEqual(sum('project content contract' in message for message in messages), 2, result)

    def test_project_launch_schema_rejects_invalid_and_duplicate_servers(self):
        launch = self.write('.agents/launch.json', '{broken')
        invalid = self.inspect()
        self.assertEqual(invalid['status'], 'failed', invalid)
        self.assertTrue(any('invalid project launch configuration' in message for message in self.error_messages(invalid)))
        launch.write_text(json.dumps({'version': 1, 'servers': [
            {'name': 'web', 'command': ['true'], 'url': 'http://127.0.0.1:3000'},
            {'name': 'web', 'command': ['true'], 'url': 'http://127.0.0.1:3001'},
        ]}))
        duplicate = self.inspect()
        self.assertEqual(duplicate['status'], 'failed', duplicate)
        self.assertTrue(any('invalid project launch configuration' in message for message in self.error_messages(duplicate)))

    def test_snapshot_without_a_legacy_client_bridge_passes(self):
        snapshot = self.tmp / 'snapshot'
        skill = snapshot / '.agents/skills/shared/SKILL.md'
        skill.parent.mkdir(parents=True)
        skill.write_text('---\nname: shared\ndescription: Fixture skill\n---\n', encoding='utf-8')
        result = self.snapshot_result(snapshot)
        self.assertEqual(result['status'], 'passed', result)

    def test_snapshot_legacy_client_directory_fails_even_when_untracked(self):
        snapshot = self.tmp / 'snapshot'
        canonical = snapshot / '.agents/skills/shared/SKILL.md'
        canonical.parent.mkdir(parents=True)
        canonical.write_text('---\nname: shared\ndescription: Fixture skill\n---\n', encoding='utf-8')
        other = snapshot / '.claude/other/shared/SKILL.md'
        other.parent.mkdir(parents=True)
        other.write_text('---\nname: other\ndescription: Fixture skill\n---\n', encoding='utf-8')
        result = self.snapshot_result(snapshot)
        self.assertEqual(result['status'], 'failed', result)
        self.assertTrue(any('forbids client-specific files' in message for message in self.error_messages(result)))

    def test_product_named_json_is_not_discovered_but_agent_config_is(self):
        self.write('testdata/settings.json', '{broken')
        self.write('testdata/skills/bad/SKILL.md', 'missing metadata')
        self.assertEqual(self.inspect()['status'], 'passed')
        self.write('.agents/settings.json', '{broken')
        result = self.inspect()
        self.assertEqual(result['status'], 'failed', result)
        self.assertIn('invalid JSON', self.error_messages(result))

    def test_snapshot_binary_skill_asset_invalidates_the_package_digest(self):
        snapshot = self.tmp / 'snapshot'
        skill = snapshot / '.agents/skills/asset/SKILL.md'
        skill.parent.mkdir(parents=True)
        skill.write_text('---\nname: asset\ndescription: Fixture skill\n---\n')
        asset = skill.parent / 'asset.bin'
        asset.write_bytes(b'one')
        first = self.snapshot_result(snapshot)
        asset.write_bytes(b'two')
        second = self.snapshot_result(snapshot)
        self.assertEqual(first['status'], 'passed', first)
        self.assertEqual(second['status'], 'passed', second)
        self.assertNotEqual(first['fingerprint'], second['fingerprint'])

    def test_lsp_command_is_not_checked_without_lsp_support(self):
        snapshot = self.tmp / 'snapshot'
        snapshot.mkdir()
        (snapshot / '.lsp.json').write_text(json.dumps({'missing': {'command': 'definitely-missing-lsp'}}), encoding='utf-8')
        result = self.snapshot_result(snapshot)
        self.assertEqual(result['status'], 'passed', result)
        self.assertNotIn('executable is unavailable', self.error_messages(result))

    def test_same_size_change_with_restored_mtime_invalidates_a_cached_pass(self):
        agents = self.write('AGENTS.md', '# Before\n')
        first = self.check()
        second = self.check()
        stamp = agents.stat().st_mtime_ns
        self.write('AGENTS.md', '# After!\n')
        os.utime(agents, ns=(stamp, stamp))
        changed = self.check()
        self.assertEqual(first['status'], 'passed', first)
        self.assertNotIn('cached', first)
        self.assertNotIn('cached', second)
        self.assertNotIn('cached', changed)
        self.assertNotEqual(first['fingerprint'], changed['fingerprint'])

    def test_retargeting_a_document_symlink_invalidates_a_cached_pass(self):
        self.write('docs/one.md', '# Linked\n')
        self.write('docs/two.md', '# Linked\n')
        link = self.root / 'docs/linked.md'
        link.symlink_to('one.md')
        self.write('AGENTS.md', '[linked](docs/linked.md#linked)\n')
        first = self.check()
        self.assertEqual(self.check()['fingerprint'], first['fingerprint'])
        link.unlink()
        link.symlink_to('two.md')
        changed = self.check()
        self.assertEqual(changed['status'], 'passed', changed)
        self.assertNotIn('cached', changed)
        self.assertNotEqual(first['fingerprint'], changed['fingerprint'])

    def test_snapshot_document_symlink_follows_the_snapshot_target(self):
        snapshot = self.tmp / 'snapshot'
        (snapshot / 'docs').mkdir(parents=True)
        self.write('docs/live.md', '# Live\n')
        self.write('docs/linked.md', '# Live\n')
        (self.root / 'docs/linked.md').unlink()
        (self.root / 'docs/linked.md').symlink_to('live.md')
        (snapshot / 'docs/snapshot.md').write_text('[missing](missing.md)\n', encoding='utf-8')
        (snapshot / 'docs/linked.md').symlink_to('snapshot.md')
        inventory = health.Inventory({self.root: snapshot})
        inventory.agents_home = self.agents
        inventory.allowed = {self.root, snapshot, self.root.resolve(), snapshot.resolve()}
        linked = self.root / 'docs/linked.md'
        inventory.add(linked, document=True)
        self.assertIn(str(self.root / 'docs/snapshot.md'), inventory.inputs)
        self.assertNotIn(str(self.root / 'docs/live.md'), inventory.inputs)
        health.inspect(inventory)
        self.assertIn('local target does not exist', self.error_messages({'errors': inventory.errors}))

    def test_each_call_performs_a_fresh_semantic_check(self):
        self.write('AGENTS.md', '# Root\n')
        with mock.patch.object(health, 'inspect', wraps=health.inspect) as inspected:
            first = self.check()
            second = self.check()
        self.assertEqual(first['status'], 'passed', first)
        self.assertNotIn('cached', first)
        self.assertNotIn('cached', second)
        self.assertEqual(inspected.call_count, 2)

    def test_project_hook_content_and_permissions_invalidate_a_cached_pass(self):
        hook = self.write('.agents/hooks/check.sh', '#!/bin/bash\ntrue\n')
        hook.chmod(0o755)
        with mock.patch.dict(os.environ, {'CLAUDE_PROJECT_DIR': str(self.tmp / 'other-project')}):
            first = self.check()
            self.assertEqual(first['status'], 'passed', first)
            self.assertEqual(self.check()['fingerprint'], first['fingerprint'])
            hook.write_text('#!/bin/bash\nif\n')
            broken = self.check()
            self.assertEqual(broken['status'], 'failed', broken)
            self.assertNotIn('cached', broken)
            self.assertTrue(any('invalid shell syntax' in error for error in self.error_messages(broken)))
            hook.write_text('#!/bin/bash\ntrue\n')
            self.assertEqual(self.check()['status'], 'passed')
            hook.chmod(0o644)
            inaccessible = self.check()
            self.assertEqual(inaccessible['status'], 'passed', inaccessible)
            self.assertNotIn('cached', inaccessible)

    def test_cached_failure_remains_visible(self):
        self.write('AGENTS.md', '[missing](missing.md)\n')
        first = self.check()
        second = self.check()
        self.assertEqual(first['status'], 'failed')
        self.assertNotIn('cached', first)
        self.assertEqual(second['status'], 'failed')
        self.assertNotIn('cached', second)
        self.assertTrue(second['errors'])



    def test_concurrent_calls_are_independent_without_a_store(self):
        self.write('AGENTS.md', '# Root\n')
        with mock.patch.object(health, 'inspect', wraps=health.inspect) as inspected:
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
                results = list(executor.map(lambda _: self.check(), range(8)))
        self.assertEqual([result['status'] for result in results], ['passed'] * 8)
        self.assertEqual(inspected.call_count, 8)
        self.assertEqual(len({result['fingerprint'] for result in results}), 1)
        self.assertFalse((self.agents / 'state').exists())

    def test_legacy_health_store_is_not_read_or_rewritten(self):
        self.write('AGENTS.md', '# Root\n')
        receipt = self.agents / 'state/health/legacy.json'
        receipt.parent.mkdir(parents=True)
        receipt.write_text('{obsolete')
        original = Path.read_text

        def guarded(path, *args, **kwargs):
            self.assertNotEqual(path, receipt)
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, 'read_text', guarded):
            self.assertEqual(self.check()['status'], 'passed')
        self.assertEqual(receipt.read_text(), '{obsolete')

    def test_mutation_during_check_makes_the_result_stale(self):
        self.write('AGENTS.md', '# Before\n')
        original = health.local_references
        changed = False

        def mutate(document, inventory, allowed):
            nonlocal changed
            result = original(document, inventory, allowed)
            if not changed:
                changed = True
                self.write('AGENTS.md', '# After!\n')
            return result

        with mock.patch.object(health, 'local_references', side_effect=mutate):
            result = self.check()
        self.assertEqual(result['status'], 'stale', result)

    def test_auth_links_sqlite_and_transcripts_are_never_inventory_inputs(self):
        auth = self.root / '.agents'
        auth.mkdir(exist_ok=True)
        auth = auth / 'auth.json'
        auth.write_bytes(b'\xffnot-json')
        self.write('history/transcript.sqlite', 'private transcript')
        self.write('transcript.sqlite', 'private transcript')
        self.write('AGENTS.md', '[authentication](.agents/auth.json#token)\n')
        read_bytes = Path.read_bytes
        read_text = Path.read_text

        def guarded(path, *args, **kwargs):
            if path == auth:
                raise AssertionError('health must not read an authentication fixture')
            return read_bytes(path, *args, **kwargs)

        def guarded_text(path, *args, **kwargs):
            if path == auth:
                raise AssertionError('health must not read an authentication fixture')
            return read_text(path, *args, **kwargs)

        with mock.patch.object(health.Path, 'read_bytes', guarded), \
                mock.patch.object(health.Path, 'read_text', guarded_text):
            inventory = health.discover(self.agents, self.registry, root=self.root, connections=False)
            self.assertNotIn(str(auth), inventory.inputs)
            self.assertFalse(any('sqlite' in path for path in inventory.inputs))
            result = self.inspect()
        self.assertEqual(result['status'], 'failed', result)
        self.assertTrue(any('outside configuration coverage' in message for message in self.error_messages(result)))

    def test_discovered_instruction_symlink_cannot_read_authentication(self):
        auth = self.root / '.agents'
        auth.mkdir(exist_ok=True)
        auth = auth / 'auth.json'
        auth.write_bytes(b'private authentication fixture')
        (self.root / 'AGENTS.md').symlink_to('.agents/auth.json')
        (self.root / '.agents/settings.json').symlink_to('auth.json')
        package = self.root / '.agents/skills/proxy'
        package.mkdir()
        (package / 'SKILL.md').symlink_to('../../auth.json')
        read_bytes, read_text = Path.read_bytes, Path.read_text

        def guarded_bytes(path, *args, **kwargs):
            if path.resolve() == auth.resolve():
                raise AssertionError('instruction symlink must not read authentication')
            return read_bytes(path, *args, **kwargs)

        def guarded_text(path, *args, **kwargs):
            if path.resolve() == auth.resolve():
                raise AssertionError('instruction symlink must not read authentication')
            return read_text(path, *args, **kwargs)

        with mock.patch.object(Path, 'read_bytes', guarded_bytes), mock.patch.object(Path, 'read_text', guarded_text):
            inventory = health.discover(self.agents, self.registry, root=self.root, connections=False)
            # A parent workspace and its registered repository can discover the
            # same entrypoint twice; repeated discovery must retain exclusion.
            inventory.add(self.root / 'AGENTS.md', document=True)
            result = health.inspect(inventory)
        self.assertEqual(result['status'], 'failed', result)
        self.assertIn('target is outside configuration coverage', self.error_messages(result))

    def test_inventory_blocks_outside_symlinks_before_any_content_read(self):
        outside = self.tmp / 'outside'
        outside.mkdir()
        private = [(outside / name).resolve() for name in ('id_rsa', 'secret')]
        for path in private:
            path.write_text('private', encoding='utf-8')
        inside = self.write('docs/inside.md', '# Inside\n')
        (self.root / 'AGENTS.md').symlink_to(private[0])
        (self.root / 'AGENTS.override.md').symlink_to(private[1])
        (self.root / 'inside.md').symlink_to(inside)
        read_bytes, read_text = Path.read_bytes, Path.read_text

        def guarded_bytes(path, *args, **kwargs):
            if path.resolve() in private:
                raise AssertionError('outside symlink must not be read')
            return read_bytes(path, *args, **kwargs)

        def guarded_text(path, *args, **kwargs):
            if path.resolve() in private:
                raise AssertionError('outside symlink must not be read')
            return read_text(path, *args, **kwargs)

        inventory = health.Inventory()
        inventory.allowed = {self.root, self.root.resolve()}
        with mock.patch.object(Path, 'read_bytes', guarded_bytes), mock.patch.object(Path, 'read_text', guarded_text):
            inventory.add(self.root / 'AGENTS.md', document=True)
            inventory.add(self.root / 'AGENTS.override.md', document=True)
            inventory.add(self.root / 'inside.md', document=True)
        self.assertEqual(inventory.inputs[str(self.root / 'AGENTS.md')], ['excluded'])
        self.assertEqual(inventory.inputs[str(self.root / 'AGENTS.override.md')], ['excluded'])
        self.assertIn(str(inside.resolve()), inventory.inputs)

    def test_connections_allow_only_explicit_client_configuration_paths(self):
        secret = self.home / '.agents/neutral-secret'
        secret.parent.mkdir()
        secret.write_text('private', encoding='utf-8')
        (self.root / 'AGENTS.md').symlink_to(secret)
        self.write('transcript.jsonl', '{"private": "transcript"}\n')
        read_text = Path.read_text

        def guarded(path, *args, **kwargs):
            if path.resolve() == secret.resolve():
                raise AssertionError('client-home secret must not be read')
            return read_text(path, *args, **kwargs)

        with mock.patch.object(Path, 'read_text', guarded):
            inventory = health.discover(self.agents, self.registry, root=self.root, connections=True)
        self.assertEqual(inventory.inputs[str(self.root / 'AGENTS.md')], ['excluded'])
        self.assertNotIn(str(self.root / 'transcript.jsonl'), inventory.inputs)


if __name__ == '__main__':
    unittest.main()
