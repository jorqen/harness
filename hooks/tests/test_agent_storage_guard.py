"""Presence-only regressions for forbidden agent memory and permanent state."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import health


class AgentStorageGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='agent-storage-', dir='/tmp'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.agents = self.tmp / '.agents'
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
        self.write('AGENTS.md', '# Project\n')
        patch = mock.patch.object(health.Path, 'home', return_value=self.home)
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, relative, content):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def check(self):
        return health.check(self.agents, self.registry, root=self.root, connections=False)

    def assert_forbidden(self, result, path):
        self.assertEqual(result['status'], 'failed', result)
        self.assertTrue(any(error['path'] == str(path) and 'forbidden' in error['message']
                            for error in result['errors']), result)

    def test_memory_filenames_are_forbidden_in_active_source_case_insensitively(self):
        for relative in ('MEMORY.md', 'docs/memory.md', '.agents/notes/MeMoRy.Md'):
            with self.subTest(relative=relative):
                path = self.write(relative, 'Legacy fixture\n')
                self.assert_forbidden(self.check(), path)
                path.unlink()
        self.assertEqual(self.check()['status'], 'passed')
        self.assertFalse((self.agents / 'state').exists())

    def test_project_agent_storage_is_rejected_without_entering_it(self):
        storage = [self.root / '.agents' / name for name in ('memory', 'state')]
        for directory in storage:
            directory.mkdir(parents=True)
            (directory / 'private.json').write_bytes(b'\xffprivate fixture')
        scandir = os.scandir

        def guarded(path):
            if Path(path).resolve() in {directory.resolve() for directory in storage}:
                raise AssertionError('health must not enter forbidden agent storage')
            return scandir(path)

        with mock.patch.object(os, 'scandir', guarded):
            result = self.check()
        for directory in storage:
            self.assert_forbidden(result, directory)

    def test_explicit_links_cannot_read_forbidden_agent_storage(self):
        targets = []
        for name in ('memory', 'state'):
            targets.append(self.write('.agents/' + name + '/private.md', 'Private fixture\n'))
        self.write('AGENTS.md', '[legacy](.agents/memory/private.md)\n[state](.agents/state/private.md)\n')
        read_bytes, read_text = Path.read_bytes, Path.read_text

        def guard(original):
            def read(path, *args, **kwargs):
                if path.resolve() in {target.resolve() for target in targets}:
                    raise AssertionError('health must not read linked forbidden storage')
                return original(path, *args, **kwargs)
            return read

        with mock.patch.object(Path, 'read_bytes', guard(read_bytes)), mock.patch.object(Path, 'read_text', guard(read_text)):
            result = self.check()
        for target in targets:
            self.assert_forbidden(result, target.parent)

    def test_link_to_memory_filename_is_rejected_before_any_body_read(self):
        target = self.write('docs/MeMoRy.Md', '# Sensitive fixture\n')
        self.write('AGENTS.md', '[legacy](docs/MeMoRy.Md#sensitive-fixture)\n')
        read_bytes, read_text = Path.read_bytes, Path.read_text

        def guard(original):
            def read(path, *args, **kwargs):
                if path.resolve() == target.resolve():
                    raise AssertionError('FORBIDDEN_MEMORY_BODY_READ')
                return original(path, *args, **kwargs)
            return read

        with mock.patch.object(Path, 'read_bytes', guard(read_bytes)), mock.patch.object(Path, 'read_text', guard(read_text)):
            result = self.check()
        self.assert_forbidden(result, target)

    def test_indexed_memory_filename_is_rejected_before_any_body_read(self):
        target = self.write('docs/MeMoRy.Md', '# Sensitive fixture\n')
        self.write('docs/AGENTS.md', '<!-- docs-index: recursive -->\n# Documentation\n')
        read_bytes, read_text = Path.read_bytes, Path.read_text

        def guard(original):
            def read(path, *args, **kwargs):
                if path.resolve() == target.resolve():
                    raise AssertionError('FORBIDDEN_MEMORY_BODY_READ')
                return original(path, *args, **kwargs)
            return read

        with mock.patch.object(Path, 'read_bytes', guard(read_bytes)), mock.patch.object(Path, 'read_text', guard(read_text)):
            result = self.check()
        self.assert_forbidden(result, target)

    def test_mixed_case_agent_storage_names_are_forbidden(self):
        for namespace, name in (('.agents', 'STATE'), ('.agents', 'Memory'),
                                ('.AGENTS', 'State'), ('.AgEnTs', 'MeMoRy')):
            with self.subTest(namespace=namespace, name=name):
                target = self.write(namespace + '/' + name + '/private.md', 'Private fixture\n')
                try:
                    self.assert_forbidden(self.check(), target.parent)
                finally:
                    shutil.rmtree(self.root / namespace)

    def test_mixed_case_agent_storage_links_do_not_read_the_target(self):
        for namespace, name in (('.agents', 'STATE'), ('.agents', 'Memory'),
                                ('.AGENTS', 'State'), ('.AgEnTs', 'MeMoRy')):
            with self.subTest(namespace=namespace, name=name):
                target = self.write(namespace + '/' + name + '/private.md', 'Private fixture\n')
                self.write('AGENTS.md', '[legacy](' + namespace + '/' + name + '/private.md)\n')
                read_bytes, read_text = Path.read_bytes, Path.read_text

                def guard(original):
                    def read(path, *args, **kwargs):
                        if path.exists() and path.samefile(target):
                            raise AssertionError('FORBIDDEN_MIXED_CASE_STORE_READ')
                        return original(path, *args, **kwargs)
                    return read

                try:
                    with mock.patch.object(Path, 'read_bytes', guard(read_bytes)), mock.patch.object(Path, 'read_text', guard(read_text)):
                        result = self.check()
                    self.assert_forbidden(result, target.parent)
                finally:
                    shutil.rmtree(self.root / namespace)
                    self.write('AGENTS.md', '# Project\n')

    def test_global_agent_state_is_rejected_before_the_skipped_tree_is_read(self):
        state = self.agents / 'state'
        state.mkdir()
        (state / 'receipt.json').write_bytes(b'\xffprivate fixture')
        inventory = health.Inventory()
        inventory.agents_home = self.agents
        inventory.allowed = {self.agents, self.agents.resolve()}
        health.tree_metadata(self.agents, inventory)
        self.assertTrue(any(error['path'] == str(state) and 'forbidden' in error['message']
                            for error in inventory.errors), inventory.errors)
        self.assertNotIn(str(state / 'receipt.json'), inventory.inputs)

    def test_agent_state_alias_is_reported_without_following_its_target(self):
        outside = self.tmp / 'outside'
        outside.mkdir()
        (outside / 'secret.md').write_bytes(b'\xffprivate fixture')
        link = self.root / '.agents/state'
        link.parent.mkdir()
        link.symlink_to(outside, target_is_directory=True)
        self.assert_forbidden(self.check(), link)

    def test_vendor_generated_shared_and_native_history_are_outside_the_guard(self):
        for relative in ('vendor/module/MEMORY.md', '.cache/go/memory.md', 'generated/MEMORY.md',
                         'node_modules/package/MEMORY.md', 'history/MEMORY.md', '.git/MEMORY.md',
                         'target/MEMORY.md', 'dependencies/MEMORY.md'):
            self.write(relative, '[unowned broken link](missing.md)\n')
        native = self.home / '.agents/projects/old/memory/MEMORY.md'
        native.parent.mkdir(parents=True)
        native.write_text('[native broken link](missing.md)\n')
        self.registry.write_text(json.dumps({'version': 2, 'gates': {str(self.root): {
            'kind': 'git', 'command': 'true', 'timeout': 1, 'shared_paths': ['dependencies'],
        }}}))
        self.write('src/state.py', 'value = {}\n')
        self.write('src/memory.go', 'package memory\n')
        self.write('docs/memory-management.md', '# Allocation\n')
        self.write('AGENTS.md', '[Memory management](docs/memory-management.md#allocation)\n')
        result = self.check()
        self.assertEqual(result['status'], 'passed', result)
        self.assertFalse((self.agents / 'state').exists())


if __name__ == '__main__':
    unittest.main()
