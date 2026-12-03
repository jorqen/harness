#!/usr/bin/env python3
import importlib.util
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


VALIDATOR_PATH = Path(__file__).resolve().parents[1] / "validate-config.py"
SPEC = importlib.util.spec_from_file_location("validate_config", VALIDATOR_PATH)
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="validate-config-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_compound_commands_and_assignments_check_every_executable(self):
        self.assertIsNone(validator.command_is_available("true && /usr/bin/true", self.tmp))
        self.assertEqual(validator.command_is_available("true && definitely_missing", self.tmp),
                         "unavailable command: definitely_missing")
        self.assertEqual(validator.command_is_available("FOO=1 missing_after_assignment", self.tmp),
                         "unavailable command: missing_after_assignment")
        self.assertEqual(validator.command_is_available(".venv/bin/python --version", self.tmp),
                         "unavailable command: .venv/bin/python")

    def test_broken_markdown_link_is_reported(self):
        document = self.tmp / "AGENTS.md"
        document.write_text("[missing](docs/missing.md)\n")
        errors = []
        validator.validate_links(document, errors)
        self.assertEqual(errors, [f"{document}:1: broken link docs/missing.md: local target does not exist"])

    def test_link_and_source_symlink_cannot_read_outside_the_allowed_roots(self):
        root, outside = self.tmp / 'workspace', self.tmp / 'outside'
        root.mkdir()
        outside.mkdir()
        secret = outside / 'ordinary-name'
        secret.write_text('# Private fixture\n')
        document = root / 'AGENTS.md'
        document.write_text('[secret](%s#private-fixture)\n' % secret)
        original_read = Path.read_text

        def guarded(path, *args, **kwargs):
            if path.resolve() == secret.resolve():
                raise AssertionError('configuration validator read an outside target')
            return original_read(path, *args, **kwargs)

        with mock.patch.object(Path, 'read_text', guarded):
            errors = []
            validator.validate_links(document, errors)
            self.assertTrue(any('outside allowed roots' in error for error in errors), errors)
            document.unlink()
            document.symlink_to(secret)
            errors = []
            validator.validate_links(document, errors)
            self.assertTrue(any('outside allowed configuration roots' in error for error in errors), errors)

    def test_explicit_roots_and_snapshot_mapping_validate_the_selected_document(self):
        live, selected, shared = (self.tmp / name for name in ('live', 'selected', 'shared'))
        for root in (live, selected, shared):
            root.mkdir()
        (live / 'guide.md').write_text('# Live\n')
        (selected / 'guide.md').write_text('# Selected\n')
        (shared / 'guide.md').write_text('# Shared\n')
        document = selected / 'AGENTS.md'
        document.write_text('[selected](%s#selected)\n[shared](%s#shared)\n' % (live / 'guide.md', shared / 'guide.md'))
        errors = []
        validator.validate_links(document, errors, logical_path=live / 'AGENTS.md',
                                 logical_roots={live: selected}, allowed_roots={selected, shared})
        self.assertEqual(errors, [])

    def shared_snapshot(self):
        import gate
        live, selected = (self.tmp / name for name in ('live', 'selected'))
        live.mkdir()
        selected.mkdir()
        live, selected = live.resolve(), selected.resolve()
        (live / 'nested').mkdir()
        (live / 'nested/AGENTS.md').write_text('# File\n')
        (live / 'shared').mkdir()
        (live / 'shared/guide.md').write_text('# Guide\n')
        (live / 'optional.md').write_text('# Optional\n')
        registry_path = self.tmp / 'gates.json'
        registry_path.write_text(json.dumps({'version': 2, 'gates': {str(live): {
            'kind': 'workspace', 'command': 'true', 'timeout': 1,
            'shared_paths': ['nested/AGENTS.md', 'shared'],
            'optional_shared_paths': ['optional.md', 'absent.md'],
        }}}))
        registry = validator.load_registry(registry_path)
        gate.link_dependencies(live, selected, registry['gates'][str(live)])
        (selected / 'AGENTS.md').write_text('[file](nested/AGENTS.md#file)\n'
                                           '[directory](shared/guide.md#guide)\n[optional](optional.md#optional)\n')
        return live, selected, registry

    def test_declared_shared_files_directories_and_optional_files_use_materialized_links(self):
        live, selected, registry = self.shared_snapshot()
        errors = []
        validator.validate_registry(registry, errors, str(live), selected)
        self.assertEqual(errors, [])

    def test_broken_or_mispointed_shared_materialization_is_rejected(self):
        live, selected, registry = self.shared_snapshot()
        wrong = live / 'wrong.md'
        wrong.write_text('# File\n')
        file_link = selected / 'nested/AGENTS.md'
        file_link.unlink()
        file_link.symlink_to(wrong)
        errors = []
        validator.validate_registry(registry, errors, str(live), selected)
        self.assertTrue(any('shared dependency' in error for error in errors), errors)
        file_link.unlink()
        file_link.symlink_to(live / 'nested/AGENTS.md')
        (live / 'nested/AGENTS.md').unlink()
        errors = []
        validator.validate_registry(registry, errors, str(live), selected)
        self.assertTrue(any('shared dependency' in error or 'missing dependency' in error for error in errors), errors)
        (live / 'nested/AGENTS.md').write_text('# File\n')
        directory_link = selected / 'shared'
        directory_link.unlink()
        directory_link.symlink_to(live / 'nested', target_is_directory=True)
        errors = []
        validator.validate_registry(registry, errors, str(live), selected)
        self.assertTrue(any('shared dependency' in error for error in errors), errors)
        directory_link.unlink()
        directory_link.symlink_to(live / 'shared', target_is_directory=True)
        (live / 'shared/guide.md').unlink()
        (live / 'shared').rmdir()
        errors = []
        validator.validate_registry(registry, errors, str(live), selected)
        self.assertTrue(any('shared dependency' in error or 'missing dependency' in error for error in errors), errors)

    def test_standard_validator_checks_opt_in_coverage_in_a_nested_snapshot(self):
        live = self.tmp / 'live'
        selected = live / 'state/run/tree'
        docs = selected / 'docs'
        docs.mkdir(parents=True)
        (selected / 'AGENTS.md').write_text('[docs](docs/README.md)\n')
        index = docs / 'README.md'
        index.write_text('<!-- docs-index: recursive -->\n# Index\n')
        (docs / 'orphan.md').write_text('# Document\n')
        registry_path = self.tmp / 'gates.json'
        registry_path.write_text(json.dumps({'version': 2, 'gates': {str(live): {
            'kind': 'workspace', 'command': 'true', 'timeout': 1,
        }}}))
        argv = [sys.executable, str(VALIDATOR_PATH), '--registry', str(registry_path),
                '--root', str(live), '--content-root', str(selected)]
        orphan = subprocess.run(argv, capture_output=True, text=True, timeout=3)
        self.assertEqual(orphan.returncode, 1, orphan.stdout + orphan.stderr)
        self.assertIn('orphan.md', orphan.stderr)
        self.assertIn('unreachable from recursive index', orphan.stderr)
        index.write_text('<!-- docs-index: recursive -->\n[document](orphan.md)\n')
        linked = subprocess.run(argv, capture_output=True, text=True, timeout=3)
        self.assertEqual(linked.returncode, 0, linked.stdout + linked.stderr)
        index.write_text('# Unmarked\n[missing](missing.md)\n')
        unmarked = subprocess.run(argv, capture_output=True, text=True, timeout=3)
        self.assertEqual(unmarked.returncode, 0, unmarked.stdout + unmarked.stderr)

    def test_index_discovery_skips_nested_repositories_and_dependency_or_history_trees(self):
        for name in ('nested', 'node_modules', 'history', 'shared'):
            directory = self.tmp / name
            directory.mkdir()
            (directory / 'README.md').write_text('<!-- docs-index: recursive -->\n')
            (directory / 'orphan.md').write_text('# Document\n')
        (self.tmp / 'nested/.git').mkdir()
        errors = []
        validator.validate_workspace(self.tmp, errors, shared_paths=[self.tmp / 'shared'])
        self.assertEqual(errors, [])

    def test_standard_validator_checks_owned_index_links_and_deduplicates_nested_indexes(self):
        live, selected, _ = self.shared_snapshot()
        docs = selected / 'docs'
        docs.mkdir()
        with (selected / 'AGENTS.md').open('a') as output:
            output.write('[docs](docs/README.md)\n')
        index = docs / 'README.md'
        (docs / 'guide.md').write_text('# Existing\n')
        argv = [sys.executable, str(VALIDATOR_PATH), '--registry', str(self.tmp / 'gates.json'),
                '--root', str(live), '--content-root', str(selected)]
        cases = [('[guide](guide.md#existing)\n[deleted](deleted.md)\n', 'local target does not exist'),
                 ('[guide](guide.md#missing)\n', 'local anchor does not exist')]
        for links, message in cases:
            with self.subTest(message=message):
                index.write_text('<!-- docs-index: recursive -->\n' + links)
                checked = subprocess.run(argv, capture_output=True, text=True, timeout=3)
                self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
                self.assertIn(message, checked.stderr)
        nested = docs / 'nested'
        nested.mkdir()
        index.write_text('<!-- docs-index: recursive -->\n[guide](guide.md#existing)\n[nested](nested/README.md)\n')
        nested_index = nested / 'README.md'
        nested_index.write_text('<!-- docs-index: recursive -->\n[guide](guide.md#missing)\n')
        (nested / 'guide.md').write_text('# Existing\n')
        duplicate = subprocess.run(argv, capture_output=True, text=True, timeout=3)
        self.assertEqual(duplicate.returncode, 1, duplicate.stdout + duplicate.stderr)
        self.assertEqual(duplicate.stderr.count('local anchor does not exist'), 1, duplicate.stderr)
        nested_index.write_text('<!-- docs-index: recursive -->\n[guide](guide.md#existing)\n')
        (selected / 'outside.md').write_text('[unrelated broken link](missing-outside.md)\n')
        (docs / '.auth').mkdir()
        (docs / '.auth/private.md').write_text('[private broken link](missing-private.md)\n')
        unmarked = selected / 'unmarked'
        unmarked.mkdir()
        (unmarked / 'README.md').write_text('[unrelated broken link](missing-unmarked.md)\n')
        with index.open('a') as output:
            output.write('[outside](../outside.md)\n')
        valid = subprocess.run(argv, capture_output=True, text=True, timeout=3)
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)

    def test_agents_indexes_preserve_coverage_anchors_and_snapshot_aliases(self):
        live, selected, _ = self.shared_snapshot()
        (live / 'docs/nested').mkdir(parents=True)
        (live / 'docs/nested/guide.md').write_text('# Live guide\n')
        nested = selected / 'docs/nested'
        nested.mkdir(parents=True)
        with (selected / 'AGENTS.md').open('a') as output:
            output.write('[docs](docs/AGENTS.md)\n')
        (selected / 'docs/AGENTS.md').write_text('<!-- docs-index: recursive -->\n[nested](nested/AGENTS.md)\n')
        index = nested / 'AGENTS.md'
        index.write_text('<!-- docs-index: recursive -->\n[guide](alias.md#snapshot-guide)\n')
        (nested / 'guide.md').write_text('# Snapshot guide\n')
        (nested / 'alias.md').symlink_to(live / 'docs/nested/guide.md')
        orphan = nested / 'orphan.md'
        orphan.write_text('# New document\n')
        argv = [sys.executable, str(VALIDATOR_PATH), '--registry', str(self.tmp / 'gates.json'),
                '--root', str(live), '--content-root', str(selected)]
        missing_route = subprocess.run(argv, capture_output=True, text=True, timeout=3)
        self.assertEqual(missing_route.returncode, 1, missing_route.stdout + missing_route.stderr)
        self.assertIn('unreachable from recursive index', missing_route.stderr)
        self.assertIn('docs/nested/AGENTS.md', missing_route.stderr)
        orphan.unlink()
        valid = subprocess.run(argv, capture_output=True, text=True, timeout=3)
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
        index.write_text('<!-- docs-index: recursive -->\n[guide](alias.md#missing)\n')
        bad_anchor = subprocess.run(argv, capture_output=True, text=True, timeout=3)
        self.assertEqual(bad_anchor.returncode, 1, bad_anchor.stdout + bad_anchor.stderr)
        self.assertEqual(bad_anchor.stderr.count('local anchor does not exist'), 1, bad_anchor.stderr)

    def test_registry_workspace_exclusions_stop_child_discovery_and_guard_only(self):
        root = self.tmp.resolve()
        (root / 'AGENTS.md').write_text('<!-- docs-index: recursive -->\n# Parent\n')
        child = root / 'selected product'
        (child / '.claude').mkdir(parents=True)
        (child / 'AGENTS.md').write_text('# Child\n')
        (child / 'README.md').write_text('<!-- docs-index: recursive -->\n# Child docs\n')
        (child / 'orphan.md').write_text('[missing](absent.md)\n')
        path = root / 'gates.json'
        path.write_text(json.dumps({'version': 2, 'gates': {
            str(root): {'kind': 'workspace', 'command': 'true', 'timeout': 1,
                        'exclude': ['selected product']},
            str(child): {'kind': 'workspace', 'command': 'true', 'timeout': 1},
        }}))
        registry = validator.load_registry(path)
        errors = []
        validator.validate_registry(registry, errors, str(root))
        self.assertEqual(errors, [])
        errors = []
        validator.validate_registry(registry, errors, str(child))
        self.assertTrue(any('forbids' in error and '.claude' in error for error in errors), errors)
        self.assertTrue(any('orphan.md' in error for error in errors), errors)
        sibling = root / 'unexcluded source/.claude'
        sibling.mkdir(parents=True)
        errors = []
        validator.validate_registry(registry, errors, str(root))
        self.assertTrue(any(str(sibling) in error and 'forbids' in error for error in errors), errors)

    def test_workspace_exclusions_do_not_hide_root_client_files(self):
        root = self.tmp.resolve()
        (root / '.claude').mkdir()
        errors = []
        registry_path = root / 'gates.json'
        registry_path.write_text(json.dumps({'version': 2, 'gates': {str(root): {
            'kind': 'workspace', 'command': 'true', 'timeout': 1, 'exclude': ['.claude'],
        }}}))
        validator.validate_registry(validator.load_registry(registry_path), errors, str(root))
        self.assertTrue(any(str(root / '.claude') in error and 'forbids' in error
                            for error in errors), errors)

    def test_snapshot_workspace_exclusions_apply_to_mapped_source_paths(self):
        live, selected = self.tmp.resolve() / 'logical workspace', self.tmp.resolve() / 'selected snapshot'
        live.mkdir()
        (selected / 'excluded product/.claude').mkdir(parents=True)
        (selected / 'AGENTS.md').write_text('<!-- docs-index: recursive -->\n# Snapshot\n')
        (selected / 'excluded product/README.md').write_text('<!-- docs-index: recursive -->\n')
        (selected / 'excluded product/orphan.md').write_text('# Not this profile\n')
        path = self.tmp / 'gates.json'
        path.write_text(json.dumps({'version': 2, 'gates': {str(live): {
            'kind': 'workspace', 'command': 'true', 'timeout': 1, 'exclude': ['excluded product'],
        }}}))
        errors = []
        validator.validate_registry(validator.load_registry(path), errors, str(live), selected)
        self.assertEqual(errors, [])

    def test_excluded_source_links_and_shared_dependencies_are_still_validated(self):
        live, selected, registry = self.shared_snapshot()
        registry['gates'][str(live)]['exclude'] = ['nested', 'shared']
        errors = []
        validator.validate_registry(registry, errors, str(live), selected)
        self.assertEqual(errors, [])
        (live / 'shared/guide.md').write_text('# Changed anchor\n')
        errors = []
        validator.validate_registry(registry, errors, str(live), selected)
        self.assertTrue(any('local anchor does not exist' in error for error in errors), errors)

    def test_excluded_index_filenames_do_not_create_graphs_but_keep_explicit_link_checks(self):
        for number, (index_name, snapshot) in enumerate(
                (name, snapshot) for name in ('AGENTS.md', 'docs/README.md') for snapshot in (False, True)):
            with self.subTest(index=index_name, snapshot=snapshot):
                live = self.tmp.resolve() / f'logical workspace {number}'
                live.mkdir()
                selected = self.tmp.resolve() / f'snapshot {number}' if snapshot else live
                selected.mkdir(exist_ok=True)
                index = selected / index_name
                index.parent.mkdir(exist_ok=True)
                index.write_text('<!-- docs-index: recursive -->\n# Index\n')
                (index.parent / 'orphan.md').write_text('# Not owned by the excluded index\n')
                if index_name != 'AGENTS.md':
                    (selected / 'AGENTS.md').write_text('[index](docs/README.md#index)\n')
                path = self.tmp / f'gates-{number}.json'
                path.write_text(json.dumps({'version': 2, 'gates': {str(live): {
                    'kind': 'workspace', 'command': 'true', 'timeout': 1, 'exclude': [index_name],
                }}}))
                registry = validator.load_registry(path)
                errors = []
                validator.validate_registry(registry, errors, str(live), selected)
                self.assertEqual(errors, [])
                if index_name == 'AGENTS.md':
                    index.write_text('<!-- docs-index: recursive -->\n[missing](missing.md)\n')
                else:
                    (selected / 'AGENTS.md').write_text('[index](docs/README.md#missing)\n')
                errors = []
                validator.validate_registry(registry, errors, str(live), selected)
                self.assertTrue(any('broken link' in error for error in errors), errors)
                self.assertFalse(any('unreachable' in error for error in errors), errors)

    def test_agents_index_is_allowed_in_a_skill_collection(self):
        skills = self.tmp / '.agents/skills'
        skills.mkdir(parents=True)
        (skills / 'AGENTS.md').write_text('<!-- docs-index: recursive -->\n# Skill catalog\n')
        errors = []
        validator.validate_workspace(self.tmp, errors)
        self.assertEqual(errors, [])

    def test_skill_package_without_skill_md_is_reported(self):
        package = self.tmp / ".agents" / "skills" / "readme-only"
        package.mkdir(parents=True)
        (package / "README.md").write_text("not a skill\n")
        errors = []
        validator.validate_workspace(self.tmp, errors)
        self.assertIn(f"{package}: skill package lacks SKILL.md", errors)

    def test_canonical_duplicate_hook_registration_is_reported(self):
        hooks = self.tmp / "hooks"
        hooks.mkdir()
        (hooks / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": "/usr/bin/true"},
            {"type": "command", "command": "  /usr/bin/true  "}
        ]}]}}))
        errors = []
        validator.validate_hooks(self.tmp, errors)
        self.assertTrue(any("duplicate common hook registration" in error for error in errors), errors)

    def test_hook_root_overrides_ambient_client_project_dir_for_both_spellings(self):
        executable = self.tmp / ".agents/hooks/pre-commit-check.sh"
        executable.parent.mkdir(parents=True)
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)
        hooks = self.tmp / "hooks"
        hooks.mkdir()
        (hooks / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [
            {"type": "command", "command": "$CLAUDE_PROJECT_DIR/.agents/hooks/pre-commit-check.sh"},
            {"type": "command", "command": "${CLAUDE_PROJECT_DIR}/.agents/hooks/pre-commit-check.sh"},
        ]}]}}))
        with mock.patch.dict("os.environ", {"CLAUDE_PROJECT_DIR": "/wrong/parent"}, clear=False):
            errors = []
            validator.hook_commands(hooks / "hooks.json", self.tmp, errors, "common")
            self.assertEqual(validator.canonical_hook_command("$CLAUDE_PROJECT_DIR/.agents/hooks/pre-commit-check.sh", self.tmp),
                             str(executable.resolve()))
            self.assertEqual(validator.canonical_hook_command("${CLAUDE_PROJECT_DIR}/.agents/hooks/pre-commit-check.sh", self.tmp),
                             str(executable.resolve()))
        self.assertTrue(any("duplicate common hook registration" in error for error in errors), errors)
        self.assertFalse(any("unavailable command" in error for error in errors), errors)

    def test_hook_root_substitution_does_not_capture_similarly_named_variables(self):
        with mock.patch.dict("os.environ", {"CLAUDE_PROJECT_DIR": "/wrong", "CLAUDE_PROJECT_DIRECTORY": "/kept"}, clear=False):
            self.assertEqual(validator.expand_hook_command("echo $CLAUDE_PROJECT_DIRECTORY $CLAUDE_PROJECT_DIR", self.tmp),
                             "echo /kept " + str(self.tmp))

    def test_required_common_hook_contract_rejects_missing_empty_and_wrong_registrations(self):
        hooks = self.tmp / "hooks.json"
        root = Path.home() / ".agents"
        current = VALIDATOR_PATH.parent / "hooks.json"
        errors = []
        validator.required_common_hook_commands(current, root, errors, allowed_roots={root, current.parent})
        self.assertEqual(errors, [])
        valid = json.loads(current.read_text())
        cases = {
            "empty": {"hooks": {}},
            "missing": {"hooks": {name: value for name, value in valid["hooks"].items() if name != "SessionStart"}},
            "wrong": {"hooks": dict(valid["hooks"], SessionStart=[{"hooks": [{"type": "command", "command": "true"}]}])},
        }
        for name, payload in cases.items():
            with self.subTest(name=name):
                hooks.write_text(json.dumps(payload))
                errors = []
                validator.required_common_hook_commands(hooks, root, errors, allowed_roots={self.tmp, root})
                self.assertTrue(any("missing required common hook registration" in error for error in errors), errors)

    def test_generic_project_hooks_do_not_require_the_common_client_set(self):
        hooks = self.tmp / "hooks"
        hooks.mkdir()
        (hooks / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}}))
        errors = []
        validator.validate_hooks(self.tmp, errors)
        self.assertEqual(errors, [])

    def test_common_hook_contract_rejects_exit_masking_arguments_type_and_matcher(self):
        current = json.loads((VALIDATOR_PATH.parent / 'hooks.json').read_text())
        hooks = self.tmp / 'hooks.json'
        root = Path.home() / '.agents'
        for change in ('mask', 'argument', 'type', 'matcher'):
            payload = copy.deepcopy(current)
            record = payload['hooks']['SessionStart'][0]['hooks'][0]
            if change == 'mask':
                record['command'] += ' || true'
            elif change == 'argument':
                record['command'] += ' --disabled'
            elif change == 'type':
                record['type'] = 'prompt'
            else:
                payload['hooks']['PostToolUse'][0]['matcher'] = '^NeverMatches$'
            hooks.write_text(json.dumps(payload))
            errors = []
            validator.required_common_hook_commands(hooks, root, errors, allowed_roots={root, self.tmp})
            self.assertTrue(any('missing required common hook registration' in error for error in errors),
                            (change, errors))

    def test_hook_cannot_read_an_outside_source(self):
        root, outside = self.tmp / 'workspace', self.tmp / 'outside'
        root.mkdir()
        outside.mkdir()
        source = outside / 'hooks.json'
        source.write_text('{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/usr/bin/true"}]}]}}')
        hooks = root / 'hooks'
        hooks.mkdir()
        (hooks / 'hooks.json').symlink_to(source)
        errors = []
        validator.validate_hooks(root, errors)
        self.assertTrue(any('hook settings are outside allowed configuration roots' in error for error in errors), errors)

    def test_common_single_registration_passes(self):
        hooks = self.tmp / "hooks"
        hooks.mkdir()
        (hooks / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": "/usr/bin/true"},
        ]}]}}))
        errors = []
        validator.validate_hooks(self.tmp, errors)
        self.assertEqual(errors, [])

    def test_common_hook_duplicates_are_reported_once(self):
        hooks = self.tmp / "hooks"
        hooks.mkdir()
        (hooks / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": "/usr/bin/true"},
            {"type": "command", "command": "  /usr/bin/true  "},
        ]}]}}))
        errors = []
        validator.validate_hooks(self.tmp, errors)
        self.assertTrue(any("duplicate common hook registration" in error for error in errors), errors)

    def test_materialized_global_skill_metadata_is_validated(self):
        skills = self.tmp / 'skills/verify-change'
        skills.mkdir(parents=True)
        skill = skills / 'SKILL.md'
        skill.write_text('missing metadata')
        errors = []
        validator.validate_skill(skill, errors, agents_home=Path.home() / '.agents')
        self.assertTrue(any('skill validation failed' in message for message in errors), errors)

    def test_shared_role_contract_rejects_deletion_of_the_kimi_reviewer(self):
        for path in validator.required_role_paths(self.tmp):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture role\n')
        errors = []
        validator.validate_shared_roles(self.tmp, errors)
        self.assertEqual(errors, [])
        path = self.tmp / 'agents/kimi/reviewer.md'
        path.unlink()
        errors = []
        validator.validate_shared_roles(self.tmp, errors)
        self.assertEqual(errors, [f'{path}: required shared role is unavailable'])
        path.write_text('fixture role\n')

    def test_common_hook_scripts_must_exist_in_the_checked_snapshot(self):
        hooks = self.tmp / 'hooks'
        hooks.mkdir()
        events = {}
        for event, command in validator.REQUIRED_COMMON_HOOKS.items():
            script = hooks / Path(validator.canonical_hook_command(command, self.tmp)).name
            script.write_text('#!/bin/sh\nexit 0\n')
            script.chmod(0o755)
            events[event] = [{'hooks': [{'type': 'command', 'command': command}]}]
            if event in validator.REQUIRED_COMMON_MATCHERS:
                events[event][0]['matcher'] = validator.REQUIRED_COMMON_MATCHERS[event]
        path = hooks / 'hooks.json'
        path.write_text(json.dumps({'hooks': events}))
        errors = []
        validator.required_common_hook_commands(path, self.tmp, errors)
        self.assertEqual(errors, [])
        (hooks / Path(validator.canonical_hook_command(
            validator.REQUIRED_COMMON_HOOKS['SessionStart'], self.tmp)).name).unlink()
        validator.required_common_hook_commands(path, self.tmp, errors)
        self.assertTrue(any('required common hook script is unavailable' in error for error in errors), errors)


if __name__ == "__main__":
    unittest.main()
