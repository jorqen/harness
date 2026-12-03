#!/usr/bin/python3
"""Structural checks for the shared agent configuration; never a product verdict.

Roots come from gates.json. Client paths below are adapters for the installed
clients, not a second project registry. No model, network or product commands run.
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import asdict
import hashlib
import importlib.util
import json
import os
import plistlib
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True

from helpers.config import (ConfigurationError, load_json, load_registry, load_skill_scopes,
                            required_role_paths, runtime_environment, tool_path)
from helpers.commands import BUILTINS, command_words, executable_path
from helpers.documents import (DocumentResolutionError, document_references, inspect_document,
                               map_document_path, reference_target, resolve_document_path)
from helpers.document_indexes import INDEX_NAMES, discover_index, inspect_indexes

VERSION = 1
AGENT_NAMES = ('AGENTS.override.md', 'AGENTS.md', 'AGENTS.MD')
AGENT_CONFIG_DIRS = {'.agents'}
SKIP_DIRS = {'.git', '.venv', 'venv', 'node_modules', 'target', 'dist', 'build', 'models',
             '__pycache__', '.mypy_cache', '.ruff_cache', '.pytest_cache', 'state',
             '.auth', '.kadr', '.jobs', 'history', 'artifacts', 'outputs', 'work'}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def absolute(path):
    return Path(os.path.abspath(os.path.expanduser(os.fspath(path))))


def metadata_target(path):
    """Configuration discovery never reads agent memory, session stores or authentication data."""
    return (not any(part in {'.auth', 'session-env', 'file-history', 'sessions', 'backups'} for part in path.parts)
            and not any(part.casefold() == '.agents' and path.parts[index + 1].casefold() in {'memory', 'state'}
                        for index, part in enumerate(path.parts[:-1]))
            and path.name.casefold() != 'memory.md'
            and path.name not in {'auth.json', 'credentials.json', '.env'}
            and not path.name.endswith(('.sqlite', '.sqlite-wal', '.sqlite-shm')))


class Inventory:
    def __init__(self, mappings=None):
        self.mappings = {absolute(k): absolute(v) for k, v in (mappings or {}).items()}
        self.inputs = {}
        self.documents = set()
        self.document_indexes = {}
        self.shared_paths = set()
        self.allowed = set()
        self.errors = []
        self.warnings = []
        self.coverage = []
        self.error_keys = set()
        self.agents_home = None
        self.registry_path = None
        self.require_common_hooks = False
        self.skill_reports = {}

    def physical(self, path):
        return map_document_path(absolute(path), self.mappings)

    def logical(self, path):
        """Map a resolved snapshot path back to the configured logical tree."""
        path = absolute(path)
        for logical, physical in sorted(self.mappings.items(), key=lambda x: len(x[1].parts), reverse=True):
            for root in (physical, physical.resolve(strict=False)):
                try:
                    return logical / path.relative_to(root)
                except ValueError:
                    pass
        return path

    def covered(self, path, physical=None):
        """Whether logical and physical input paths stay inside registered roots."""
        if not self.allowed:
            return True
        path = absolute(path)
        physical = self.physical(path) if physical is None else absolute(physical)
        try:
            resolved = resolve_document_path(physical, logical_roots=self.mappings, shared_paths=self.shared_paths)
        except DocumentResolutionError:
            return False
        candidates = (path, physical, resolved)
        roots = tuple(absolute(root) for root in self.allowed)
        return all(any(candidate == root or root in candidate.parents for root in roots)
                   for candidate in candidates)

    def add(self, path, document=False):
        path = absolute(path)
        physical = self.physical(path)
        key = str(path)
        if key in self.inputs and (not document or self.inputs[key][0] == 'excluded'):
            return
        try:
            resolved = resolve_document_path(path, logical_roots=self.mappings,
                                             shared_paths=self.shared_paths,
                                             allowed_roots=self.allowed or None, target_filter=metadata_target)
        except DocumentResolutionError as error:
            self.inputs[key] = ['excluded']
            self.error(path, 'target is outside configuration coverage' if str(error) == 'outside allowed roots' else str(error))
            return
        if not self.covered(path, resolved):
            self.inputs[key] = ['excluded']
            self.error(path, 'target is outside configuration coverage')
            return
        if key in self.inputs:
            if resolved.is_file():
                document_path = self.logical(resolved)
                self.documents.add(document_path)
                self.add(document_path)
            return
        try:
            info = (physical if physical.is_symlink() else resolved).lstat()
            if physical.is_symlink():
                self.inputs[key] = ['link', info.st_mode, os.readlink(physical), str(resolved)]
                if resolved.exists():
                    # Only explicitly discovered links are followed, never a client home.
                    self.add(self.logical(resolved), document=document and resolved.is_file())
                else:
                    self.error(path, 'broken symbolic link')
            elif resolved.is_file():
                data = resolved.read_bytes()
                self.inputs[key] = ['file', info.st_mode, hashlib.sha256(data).hexdigest()]
            elif resolved.is_dir():
                # The names are part of topology: adding/removing a skill invalidates a pass.
                self.inputs[key] = ['directory', info.st_mode, sorted(p.name for p in resolved.iterdir())]
            else:
                self.inputs[key] = ['unsupported', info.st_mode]
                self.error(path, 'unsupported input type')
            if path.name in AGENT_NAMES and resolved.is_file() and not resolved.read_bytes().strip():
                self.error(path, 'instruction file is empty')
            if document and resolved.is_file():
                document_path = self.logical(resolved)
                self.documents.add(document_path)
                if document_path != path:
                    self.add(document_path)
                    for parent in path.parents:
                        if self.covered(parent) and parent.is_symlink():
                            self.add(parent)
        except FileNotFoundError:
            self.inputs[key] = ['missing']
        except OSError as error:
            self.inputs[key] = ['unreadable', type(error).__name__]
            self.error(path, 'cannot read configuration input: ' + type(error).__name__)

    def error(self, path, message, line=0):
        item = (str(path), line, message)
        if item not in self.error_keys:
            self.error_keys.add(item)
            self.errors.append({'path': str(path), 'line': line, 'message': message})

    def warn(self, path, message):
        self.warnings.append({'path': str(path), 'line': 0, 'message': message})

    def executable(self, path):
        path = absolute(path)
        physical = self.physical(path)
        try:
            info = physical.stat()
            if physical.suffix in {'.py', '.sh', '.rules', '.js'}:
                self.add(path)
            else:
                self.inputs[str(path)] = ['executable', str(physical.resolve()), info.st_mode,
                                          info.st_size, info.st_mtime_ns, info.st_ctime_ns]
            if not physical.is_file() or not os.access(physical, os.X_OK):
                self.error(path, 'executable is unavailable')
        except OSError:
            self.inputs[str(path)] = ['missing-executable']
            self.error(path, 'executable is unavailable')

    def dependency(self, path):
        path = absolute(path)
        if str(path) in self.inputs:
            return
        physical = self.physical(path)
        try:
            info = physical.stat()
            self.inputs[str(path)] = ['dependency', str(physical.resolve()), info.st_mode,
                                      info.st_size, info.st_mtime_ns, info.st_ctime_ns]
        except OSError:
            self.inputs[str(path)] = ['missing-dependency']
            self.error(path, 'declared dependency is unavailable')


def local_references(document, inventory, allowed):
    """Collect supported links without loading archives or unrelated home files."""
    try:
        physical = resolve_document_path(document, logical_roots=inventory.mappings,
                                         shared_paths=inventory.shared_paths,
                                         allowed_roots=allowed, target_filter=metadata_target)
        text = physical.read_text(encoding='utf-8')
    except (OSError, UnicodeError, DocumentResolutionError):
        inventory.error(document, 'document cannot be read as UTF-8')
        return []
    discovered = []
    for reference in document_references(text, document):
        parts = reference_target(reference.target)
        if parts is None:
            continue
        name = parts[0]
        target_path = absolute(Path(name).expanduser() if name.startswith('~/') or name.startswith('/')
                               else document.parent / name) if name else document
        if not metadata_target(target_path):
            continue
        if not any(target_path == root or root in target_path.parents for root in allowed):
            continue
        try:
            resolved = resolve_document_path(target_path, logical_roots=inventory.mappings,
                                             shared_paths=inventory.shared_paths,
                                             allowed_roots=allowed, target_filter=metadata_target)
        except DocumentResolutionError:
            continue
        active_document = target_path.suffix.lower() == '.md' and not any(p in {'history', 'artifacts'} for p in target_path.parts)
        inventory.add(target_path, document=active_document)
        if active_document:
            if resolved.is_file():
                discovered.append(inventory.logical(resolved))
    return discovered


def is_skill_location(root, physical_root, relative):
    """Return whether a walked directory is a declared agent skill collection."""
    parts = relative.parts
    if root.name == '.agents':
        return bool(parts) and parts[0] == 'skills'
    if len(parts) >= 2 and parts[0] == '.agents' and parts[1] == 'skills':
        return True
    return bool(parts) and parts[0] == 'skills'


def project_tree_contract(logical, physical, directories, files, inventory):
    """Reject client-specific entrypoints anywhere in a project metadata tree."""
    for name in ('AGENTS.override.md', 'AGENTS.MD'):
        if name in files:
            inventory.error(logical / name, 'project content contract permits only AGENTS.md')
    if '.claude' in directories:
        inventory.error(logical / '.claude', 'project content contract forbids client-specific files')


def agent_storage_contract(logical, directories, files, inventory):
    """Reject restored memory/state by name without reading or entering the store."""
    if logical.name.casefold() == '.agents' or logical == inventory.agents_home:
        forbidden = {name for name in directories + files if name.casefold() in {'memory', 'state'}}
        for name in sorted(forbidden):
            inventory.error(logical / name, 'persistent agent %s storage is forbidden' % name)
        directories[:] = [name for name in directories if name not in forbidden]
    for name in files:
        if name.casefold() == 'memory.md':
            inventory.error(logical / name, 'MEMORY.md is forbidden in active source; use thematic documentation')


def tree_metadata(root, inventory, project=False):
    """Find agent entrypoints; don't inventory product code or client session stores."""
    physical = inventory.physical(root)
    inventory.add(root)
    if not inventory.covered(root, physical) or not physical.is_dir():
        inventory.error(root, 'configured root is unavailable')
        return
    shared = {inventory.physical(path) for path in inventory.shared_paths}
    for current, directories, files in os.walk(physical, followlinks=False):
        relative = Path(current).relative_to(physical)
        logical = root / relative
        agent_storage_contract(logical, directories,
                               [name for name in files if Path(current) / name not in shared], inventory)
        directories[:] = [n for n in directories if n not in SKIP_DIRS
                          and n not in {'vendor', '.cache', 'generated'}
                          and Path(current) / n not in shared
                          and metadata_target(Path(current) / n)]
        if project:
            project_tree_contract(logical, Path(current), directories, files, inventory)
        agent_location = root.name == '.agents' or any(part in AGENT_CONFIG_DIRS for part in relative.parts)
        skill_location = is_skill_location(root, physical, relative)
        inventory.add(logical)
        for name in AGENT_NAMES:
            if name in files:
                inventory.add(logical / name, document=True)
        for name in sorted(INDEX_NAMES.intersection(files)):
            discover_index(logical / name, inventory, skip_dirs=SKIP_DIRS, target_filter=metadata_target)
        for name in files:
            root_lsp_or_mcp = name in {'.lsp.json', '.mcp.json'} and (not relative.parts or agent_location)
            agent_config = name in {'settings.json', 'settings.local.json', 'plugin.json', 'hooks.json', 'config.toml'} and agent_location
            if root_lsp_or_mcp or agent_config or (relative.parts == ('.agents',) and name == 'launch.json'):
                inventory.add(logical / name)
            if root.name == '.agents' and (name.endswith(('.py', '.sh', '.rules', '.toml', '.json', '.yaml'))
                                           or relative.parts and relative.parts[0] == 'bin'):
                inventory.add(logical / name)
            if (any(part == '.agents' for part in relative.parts)
                    and any(part in {'hooks', 'scripts'} for part in relative.parts)
                    and name.endswith(('.py', '.sh', '.rules', '.js', '.ts', '.json', '.yaml', '.toml'))):
                inventory.add(logical / name)
        if skill_location:
            inventory.add(logical)
            for name in files:
                if name == 'SKILL.md' or name.endswith('.md'):
                    inventory.add(logical / name, document=True)
                elif name == 'openai.yaml':
                    inventory.add(logical / name)
        # Symlinked skill collections are discovered explicitly below.
        directories[:] = [n for n in directories if not (Path(current) / n).is_symlink()]


def skill_packages(path, inventory):
    inventory.add(path)
    physical = inventory.physical(path)
    if not inventory.covered(path, physical) or not physical.is_dir():
        return {}
    packages = {}
    for child in sorted(physical.iterdir()):
        if child.name.startswith('.') or child.name in INDEX_NAMES:
            continue
        logical = path / child.name
        inventory.add(logical)
        if not inventory.covered(logical, child):
            continue
        if not child.is_dir() or not (child / 'SKILL.md').is_file():
            inventory.error(logical, 'skill package lacks SKILL.md')
            continue
        packages[child.name] = child.resolve()
        package_root = child.resolve() if child.is_symlink() else logical
        skill = package_root / 'SKILL.md'
        inventory.add(skill, document=True)
        for parent, dirs, files in os.walk(child.resolve()):
            dirs[:] = [n for n in dirs if n not in SKIP_DIRS]
            for name in files:
                file = package_root / Path(parent).relative_to(child.resolve()) / name
                if file.suffix.lower() in {'.md', '.yaml', '.json', '.py', '.sh', '.toml'}:
                    inventory.add(file, document=file.suffix.lower() == '.md')
    return packages


def snapshot_path_is_tracked(root, path):
    """Whether a materialized Git snapshot still tracks ``path`` in its index."""
    try:
        relative = Path(path).relative_to(root).as_posix()
    except ValueError:
        return False
    result = subprocess.run(['/usr/bin/git', '-C', str(root), 'ls-files', '--error-unmatch', '--', relative],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                            env=runtime_environment())
    return result.returncode == 0


def git_worktrees(root):
    result = subprocess.run(['/usr/bin/git', '-C', str(root), 'worktree', 'list', '--porcelain', '-z'],
                            capture_output=True, env=runtime_environment(), check=False)
    return [absolute(os.fsdecode(row[9:])) for row in result.stdout.split(b'\0')
            if row.startswith(b'worktree ')] if result.returncode == 0 else []


def client_allowed_paths(home):
    """Return the narrow, explicit client configuration graph roots."""
    return {home / 'Library/Application Support/go/env'}


def config_validator():
    spec = importlib.util.spec_from_file_location('agent_config_validator', Path(__file__).with_name('validate-config.py'))
    validator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(validator)
    return validator


def skill_contract_path(logical):
    # Discovery already limits the skill graph.  A valid adapter can resolve to
    # optional-skills, so its physical location must not weaken the contract.
    return Path(logical).name == 'SKILL.md'


def project_skill_contracts(inventory):
    """Run the portable package validator and retain its full package digest."""
    runner = inventory.physical(inventory.agents_home) / 'bin' / 'project-skills'
    inventory.add(inventory.agents_home / 'bin' / 'project-skills')
    inventory.add(inventory.agents_home / 'hooks' / 'project_context.py')
    if not runner.is_file() or not os.access(runner, os.R_OK):
        inventory.error(inventory.agents_home / 'bin' / 'project-skills', 'project skill validator is unavailable')
        return
    for logical in list(inventory.inputs):
        if inventory.inputs[logical][0] == 'excluded' or not skill_contract_path(logical):
            continue
        skill = inventory.physical(logical)
        if not skill.is_file():
            continue
        try:
            checked = subprocess.run(['/opt/homebrew/bin/python3', str(runner), 'validate', '--package', str(skill.parent),
                                      '--json', '--agents-home', str(inventory.physical(inventory.agents_home))],
                                     capture_output=True, text=True, check=False, timeout=20)
            report = json.loads(checked.stdout)
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as error:
            inventory.error(logical, 'project skill validation is unavailable: ' + type(error).__name__)
            continue
        errors = report.get('errors') if isinstance(report, dict) else None
        digest = report.get('package_sha256') if isinstance(report, dict) else None
        if (not isinstance(errors, list) or not all(isinstance(error, str) for error in errors)
                or (not errors and not isinstance(digest, str))):
            inventory.error(logical, 'project skill validator returned an invalid contract')
            continue
        inventory.inputs['skill-package:' + logical] = ['project-skills', digest if isinstance(digest, str) else 'invalid']
        inventory.skill_reports[logical] = (checked.returncode, errors, checked.stderr.strip())


def generated_client_contract(inventory):
    root = inventory.physical(inventory.agents_home)
    generator = root / 'bin' / 'generate-clients'
    if not generator.is_file() or not os.access(generator, os.R_OK):
        inventory.error(inventory.agents_home / 'bin' / 'generate-clients', 'generated client checker is unavailable')
        return
    try:
        checked = subprocess.run(['/opt/homebrew/bin/python3', str(generator), '--check', '--agents-home', str(root)],
                                 capture_output=True, text=True, check=False, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as error:
        inventory.error(inventory.agents_home / 'bin' / 'generate-clients',
                        'generated client checker is unavailable: ' + type(error).__name__)
        return
    if checked.returncode:
        inventory.error(inventory.agents_home / 'bin' / 'generate-clients',
                        'generated client files are invalid: ' + (checked.stderr or checked.stdout).strip())


def launch_contracts(inventory):
    runner = inventory.physical(inventory.agents_home) / 'bin' / 'project-launch'
    for logical in list(inventory.inputs):
        if Path(logical).name != 'launch.json' or Path(logical).parent.name != '.agents':
            continue
        try:
            checked = subprocess.run(['/opt/homebrew/bin/python3', str(runner), 'validate', '--config',
                                      str(inventory.physical(logical))], capture_output=True, text=True,
                                     check=False, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as error:
            inventory.error(logical, 'project launch validator is unavailable: ' + type(error).__name__)
            continue
        if checked.returncode:
            inventory.error(logical, 'invalid project launch configuration: ' + (checked.stderr or checked.stdout).strip())


def hook_inputs(inventory):
    """Capture effective hook commands and their executables before cache lookup."""
    validator = config_validator()
    for logical in list(inventory.inputs):
        if inventory.inputs[logical][0] == 'excluded':
            continue
        path = Path(logical)
        if path.name != 'hooks.json':
            continue
        physical = inventory.physical(path)
        if not physical.is_file():
            continue
        try:
            payload = load_json(physical)
            events = payload.get('hooks', {}) if isinstance(payload, dict) else {}
            for event, groups in events.items() if isinstance(events, dict) else ():
                for group in groups if isinstance(groups, list) else ():
                    for hook in group.get('hooks', []) if isinstance(group, dict) and isinstance(group.get('hooks'), list) else ():
                        command = hook.get('command') if isinstance(hook, dict) else None
                        if not isinstance(command, str):
                            continue
                        expanded = validator.expand_hook_command(command, physical.parent.parent)
                        inventory.inputs['hook-command:' + logical + ':' + event + ':' + fingerprint(command)] = ['effective-command', fingerprint(expanded)]
                        for word in command_words(expanded):
                            executable = executable_path(word, physical.parent.parent, runtime_environment())
                            if executable is not None:
                                inventory.executable(executable)
        except (ValueError, OSError):
            # The shared schema checker reports the malformed definition.
            continue


def discover(agents, registry_path, root=None, content_root=None, connections=True, context=None):
    home = Path.home()
    mappings = {root: content_root} if root and content_root else {}
    inventory = Inventory(mappings)
    inventory.agents_home = agents
    inventory.registry_path = registry_path
    inventory.require_common_hooks = root is None or absolute(root) == absolute(agents)
    inventory.add(registry_path)
    registry = load_registry(inventory.physical(registry_path))
    for configured, entry in registry['gates'].items():
        if root and absolute(configured).resolve() != absolute(root).resolve():
            continue
        base = absolute(root) if root else absolute(configured)
        inventory.shared_paths.update(base / value for value in entry.get('shared_paths', [])
                                      + entry.get('optional_shared_paths', []))
        for item in entry.get('dependencies', []) + entry.get('shared_paths', []):
            inventory.dependency(Path(item) if os.path.isabs(item) else base / item)
        for item in entry.get('optional_shared_paths', []):
            if inventory.physical(base / item).exists():
                inventory.dependency(base / item)
        tool_check = entry.get('pre_tool_check')
        if tool_check:
            target = base / tool_check['path']
            inventory.executable(target)
        commands = [entry['command'], *[addon['command'] for addon in entry.get('addons', {}).values()]]
        if entry.get('prepare'):
            commands.append(entry['prepare'])
        for command in commands:
            try:
                for word in command_words(command):
                    executable = executable_path(word, inventory.physical(base), runtime_environment())
                    if executable is not None:
                        inventory.executable(executable)
                    elif word not in BUILTINS:
                        inventory.inputs['command:' + word] = ['missing-command']
                        inventory.error(base, 'declared executable is unavailable: ' + word)
            except ValueError:
                inventory.error(base, 'invalid declared check command')
    roots = {absolute(root)} if root else {absolute(r) for r in registry['gates']}
    if not root:
        roots.add(home / 'Projects')
        if context:
            location = absolute(context)
            result = subprocess.run(['/usr/bin/git', '-C', str(location), 'rev-parse', '--show-toplevel'],
                                    capture_output=True, text=True, check=False, env=runtime_environment())
            roots.add(absolute(result.stdout.strip()) if result.returncode == 0 else location)
        for configured in list(roots):
            roots.update(git_worktrees(configured))
    allowed = {agents, home / 'Projects', *roots}
    allowed.update(inventory.mappings.values())
    allowed.update(path.resolve() for path in list(allowed))
    allowed.update(path.resolve() for path in inventory.shared_paths)
    allowed.add(Path(__file__).parent)
    allowed.add(Path(__file__).parent.resolve())
    if connections and not content_root:
        # Client adapters and installed configuration are explicit structural
        # inputs.  These narrow roots avoid granting all of the user's home.
        allowed.update(client_allowed_paths(home))
    inventory.allowed = allowed
    project_runner = agents / 'bin/project-skills'
    inventory.allowed.update({project_runner, inventory.physical(project_runner).resolve(strict=False), Path('/opt/homebrew/bin/python3')})
    inventory.executable('/opt/homebrew/bin/python3')
    if inventory.require_common_hooks:
        inventory.add(agents / 'hooks/hooks.json')
        project_skill = agents / 'skills/project-skills/SKILL.md'
        inventory.allowed.add(inventory.physical(project_skill).resolve(strict=False))
        inventory.add(project_skill, document=True)
        if not inventory.physical(project_skill).is_file():
            inventory.error(project_skill, 'required shared project skill is unavailable')
        for role in required_role_paths(agents):
            inventory.add(role, document=role.suffix == '.md')
            if not inventory.physical(role).is_file():
                inventory.error(role, 'required shared role is unavailable')
    if not root:
        tree_metadata(agents, inventory)
        skill_packages(agents / 'skills', inventory)
        manifest = agents / 'skill-scopes.json'
        inventory.add(manifest)
        try:
            for kind, identity, skills in load_skill_scopes(inventory.physical(manifest)):
                inventory.add(identity)
                for name in skills:
                    inventory.add(agents / 'optional-skills' / name / 'SKILL.md', document=True)
        except (ValueError, OSError) as error:
            inventory.error(manifest, str(error))
        for path in (agents / 'agents').glob('*/*'):
            if path.suffix in {'.md', '.toml'}:
                inventory.add(path, document=path.suffix == '.md')
        for path in (agents / 'config').glob('*'):
            if path.is_file():
                inventory.add(path)
    for current in sorted(roots):
        tree_metadata(current, inventory, project=absolute(current) != absolute(agents))
        skill_packages(current / '.agents/skills', inventory)
    if connections and not content_root:
        # Narrow client configuration roots avoid granting all of the user's home.
        inventory.add(home / 'Library/Application Support/go/env')
    hook_inputs(inventory)
    pending = list(inventory.documents)
    visited = set()
    while pending:
        document = pending.pop()
        if document in visited:
            continue
        visited.add(document)
        pending.extend(local_references(document, inventory, allowed))
    # Validator changes invalidate receipts even when the project metadata is unchanged.
    for path in [Path(__file__), *Path(__file__).parent.glob('helpers/*.py')]:
        inventory.add(path)
    for name in ('common.sh', 'session-start.sh', 'post-edit.sh', 'pre-tool.sh', 'subagent-start.sh',
                 'project-tool-check.py', 'validate-config.py', 'project_context.py', 'context_session.py'):
        inventory.add(Path(__file__).parent / name)
    for path in (agents / 'bin/generate-clients', agents / 'bin/project-launch', agents / 'config/client-profile.json'):
        inventory.allowed.add(inventory.physical(path).resolve(strict=False))
        inventory.add(path)
    project_skill_contracts(inventory)
    if any(Path(path).suffix in {'.toml', '.yaml'} or Path(path).name == 'SKILL.md' for path in inventory.inputs):
        parser = '/opt/homebrew/bin/python3'
        inventory.allowed.add(Path(parser))
        inventory.executable(parser)
        version = subprocess.run([parser, '-B', '-c', "import sys,importlib.metadata;print(sys.version);print(importlib.metadata.version('PyYAML'))"],
                                 capture_output=True, text=True, check=False, timeout=10)
        inventory.inputs['metadata-parser-version'] = [parser, version.returncode, version.stdout.strip()]
    return inventory


def inspect(inventory):
    """Validate the already inventoried inputs; called only on a cache miss."""
    inspect_indexes(inventory)
    if inventory.require_common_hooks:
        generated_client_contract(inventory)
    launch_contracts(inventory)
    for document in sorted(inventory.documents):
        result = inspect_document(inventory.physical(document), logical_path=document,
                                  logical_roots=inventory.mappings, allowed_roots=inventory.allowed,
                                  shared_paths=inventory.shared_paths,
                                  target_filter=metadata_target)
        inventory.errors.extend(asdict(finding) for finding in result.findings)
    # Reuse the hook contract validator rather than maintaining another schema.
    validator = config_validator()
    hook_errors = []
    common_root = inventory.physical(inventory.agents_home)
    common_input = inventory.inputs.get(str(inventory.agents_home / 'hooks/hooks.json'), [])
    common = (set() if common_input == ['excluded'] else
              validator.required_common_hook_commands(common_root / 'hooks/hooks.json', common_root, hook_errors,
                                                       allowed_roots=inventory.allowed)
              if inventory.require_common_hooks or common_input else set())
    inventory.errors.extend({'path': str(inventory.agents_home), 'line': 0, 'message': message} for message in hook_errors)
    for logical in list(inventory.inputs):
        if inventory.inputs[logical][0] == 'excluded':
            continue
        path = inventory.physical(logical)
        if skill_contract_path(logical):
            report = inventory.skill_reports.get(logical)
            if report is not None:
                returncode, errors, stderr = report
                if returncode or errors:
                    inventory.error(logical, 'skill validation failed: ' + ('; '.join(errors) or stderr or 'validator failed without errors'))
        if path.is_file() and path.suffix == '.json':
            try:
                load_json(path)
            except (ValueError, UnicodeError, OSError):
                inventory.error(logical, 'invalid JSON')
            if path.name == 'skill-scopes.json':
                try:
                    scopes = load_skill_scopes(path)
                    for kind, identity, skills in scopes:
                        if not Path(identity).is_dir():
                            inventory.error(logical, 'skill scope identity is unavailable: ' + identity)
                        for name in skills:
                            target = path.parent / 'optional-skills' / name / 'SKILL.md'
                            if not target.is_file():
                                inventory.error(logical, 'unknown optional skill: ' + name)
                except (ValueError, OSError) as error:
                    inventory.error(logical, str(error))
        if path.is_file() and path.suffix == '.plist':
            try:
                plistlib.loads(path.read_bytes())
            except (ValueError, OSError):
                inventory.error(logical, 'invalid application version metadata')
        if path.is_file() and path.suffix in {'.py', '.rules'}:
            try:
                ast.parse(path.read_text(encoding='utf-8'), filename=str(logical))
            except (SyntaxError, UnicodeError, OSError) as error:
                inventory.error(logical, 'invalid Python/rules syntax: ' + str(error))
        if path.is_file() and path.suffix == '.sh':
            checked = subprocess.run(['/bin/bash', '-n', str(path)], capture_output=True, text=True, check=False)
            if checked.returncode:
                inventory.error(logical, 'invalid shell syntax: ' + checked.stderr.strip())
    structured = []
    for logical in inventory.inputs:
        if inventory.inputs[logical][0] == 'excluded':
            continue
        path = inventory.physical(logical)
        if not path.is_file():
            continue
        role = '/agents/kimi/' in logical
        if path.suffix == '.toml' or path.name == 'openai.yaml' or path.name == 'SKILL.md' or role and path.suffix == '.md':
            text = path.read_text(encoding='utf-8')
            format_name = 'toml' if path.suffix == '.toml' else 'yaml'
            if path.suffix == '.md':
                if not text.startswith('---\n') or '\n---' not in text[4:]:
                    inventory.error(logical, 'missing YAML metadata')
                    continue
                text = text[4:].split('\n---', 1)[0]
            structured.append({'path': logical, 'format': format_name, 'text': text,
                               'required': ['name', 'description'] if path.name == 'SKILL.md' or role else []})
    if structured:
        # The installed gate runtime owns TOML/YAML parsing. Never invoke an AI runtime.
        parser = Path('/opt/homebrew/bin/python3')
        code = """import json,sys,tomllib,yaml
out=[]
for item in json.load(sys.stdin):
 try:
  data=tomllib.loads(item['text']) if item['format']=='toml' else yaml.safe_load(item['text'])
  if not isinstance(data,dict): raise ValueError('metadata must be an object')
  if any(not isinstance(data.get(k),str) or not data[k].strip() for k in item['required']): raise ValueError('required metadata is absent')
 except Exception as e:
  out.append({'path':item['path'],'line':0,'message':'invalid '+item['format']+' metadata: '+type(e).__name__})
print(json.dumps(out))
"""
        checked = subprocess.run([str(parser), '-B', '-c', code], input=json.dumps(structured),
                                 capture_output=True, text=True, check=False, timeout=20)
        if checked.returncode:
            inventory.error(parser, 'TOML/YAML parser is unavailable; metadata was not validated')
        else:
            inventory.errors.extend(json.loads(checked.stdout))
    return {'version': VERSION, 'status': 'failed' if inventory.errors else 'passed',
            'inputs': len(inventory.inputs), 'documents': len(inventory.documents),
            'errors': inventory.errors, 'warnings': inventory.warnings,
            'coverage': inventory.coverage,
            'runtime': 'not_verified', 'meaning': 'requires_source_verification'}


def check(agents, registry_path, root=None, content_root=None, connections=True, context=None):
    def inventory_key(inventory):
        return fingerprint({'version': VERSION, 'python': list(sys.version_info[:3]), 'inputs': inventory.inputs})

    before = discover(agents, registry_path, root, content_root, connections, context)
    key = inventory_key(before)
    result = inspect(before)
    after = discover(agents, registry_path, root, content_root, connections, context)
    if key != inventory_key(after):
        result['status'] = 'stale'
        result['errors'].append({'path': str(agents), 'line': 0, 'message': 'configuration changed during validation'})
    return dict(result, fingerprint=key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check'])
    parser.add_argument('--agents-home', type=Path, default=Path.home() / '.agents')
    parser.add_argument('--registry', type=Path)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--content-root', type=Path)
    parser.add_argument('--context', type=Path, help='also discover the current task root, even outside the registry')
    parser.add_argument('--no-connections', action='store_true')
    parser.add_argument('--quiet', action='store_true', help='print only structural failures')
    args = parser.parse_args()
    try:
        result = check(absolute(args.agents_home), args.registry or args.agents_home / 'gates.json',
                       absolute(args.root) if args.root else None, args.content_root,
                       not args.no_connections, args.context)
    except (ConfigurationError, OSError, ValueError, TypeError, RuntimeError) as error:
        result = {'status': 'failed', 'errors': [{'path': str(args.agents_home), 'line': 0,
                                                'message': str(error)}], 'runtime': 'not_verified'}
    if args.quiet:
        for finding in result.get('errors', []):
            print('Оснастка: %s:%s: %s' % (finding['path'], finding.get('line', 0), finding['message']))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    sys.exit(main())
