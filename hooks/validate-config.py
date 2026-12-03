#!/usr/bin/env python3
"""Validate the shared gate registry and its declared workspace metadata."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from helpers.config import ConfigurationError, excluded_path, load_registry, required_role_paths, runtime_environment
from helpers.commands import BUILTINS, command_words, executable_path
from helpers.documents import DocumentResolutionError, _allowed_target, inspect_document, resolve_document_path
from helpers.document_indexes import INDEX_NAMES


SKILL_SERVICE_FILES = {".DS_Store", ".gitkeep", *INDEX_NAMES}
PROJECT_SKILLS_PYTHON = Path('/opt/homebrew/bin/python3')
REQUIRED_COMMON_HOOKS = {
    "SessionStart": '"$HOME/.agents/hooks/session-start.sh"',
    "PostToolUse": '"$HOME/.agents/hooks/post-edit.sh"',
    "PreToolUse": '"$HOME/.agents/hooks/pre-tool.sh"',
    "SubagentStart": '"$HOME/.agents/hooks/subagent-start.sh"',
}
REQUIRED_COMMON_MATCHERS = {'PostToolUse': 'Edit|Write', 'PreToolUse': 'Bash'}
def command_is_available(command: str, root: Path) -> str | None:
    try:
        subprocess.run(["/bin/sh", "-n", "-c", command], check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.PIPE, text=True, env=runtime_environment())
    except subprocess.CalledProcessError as exc:
        return f"invalid shell command: {exc.stderr.strip()}"
    try:
        words = command_words(command)
    except ValueError as exc:
        return f"invalid shell command: {exc}"
    for executable in words:
        target = executable_path(executable, root, runtime_environment())
        if target is None and executable not in BUILTINS:
            return f"unavailable command: {executable}"
        if target is not None and (not target.is_file() or not os.access(target, os.X_OK)):
            return f"unavailable command: {executable}"
    return None


def validate_links(document: Path, errors: list[str], *, allowed_roots=None,
                   logical_path: Path | None = None, logical_roots=None, shared_paths=None,
                   checked_documents: set[Path] | None = None) -> None:
    from health import metadata_target
    allowed = allowed_roots if allowed_roots is not None else [document.parent]
    try:
        source = resolve_document_path(document, logical_roots=logical_roots, allowed_roots=allowed,
                                       shared_paths=shared_paths, target_filter=metadata_target)
    except DocumentResolutionError as error:
        errors.append(f"{document}: document is outside allowed configuration roots: {error}")
        return
    if checked_documents is not None:
        if source in checked_documents:
            return
        checked_documents.add(source)
    for finding in inspect_document(source, target_filter=metadata_target, allowed_roots=allowed,
                                    logical_path=logical_path, logical_roots=logical_roots,
                                    shared_paths=shared_paths).findings:
        errors.append(f"{document}:{finding.line}: broken link {finding.target}: {finding.message}")


def project_skills_runner(agents_home: Path) -> Path:
    """The portable validator is materialized with the shared agent snapshot."""
    return Path(agents_home) / 'bin' / 'project-skills'


def validate_skill(skill: Path, errors: list[str], *, agents_home: Path | None = None,
                   allowed_roots=None) -> None:
    from health import metadata_target
    allowed = allowed_roots if allowed_roots is not None else [skill.parent]
    if not metadata_target(skill.resolve()) or not _allowed_target(skill, allowed, None):
        errors.append(f"{skill}: skill is outside allowed configuration roots")
        return
    home = Path(agents_home) if agents_home is not None else Path.home() / '.agents'
    runner = project_skills_runner(home)
    if not PROJECT_SKILLS_PYTHON.is_file() or not os.access(PROJECT_SKILLS_PYTHON, os.X_OK):
        errors.append(f"{skill}: project skill validator Python is unavailable: {PROJECT_SKILLS_PYTHON}")
        return
    if not runner.is_file() or not os.access(runner, os.R_OK):
        errors.append(f"{skill}: project skill validator is unavailable: {runner}")
        return
    try:
        result = subprocess.run([str(PROJECT_SKILLS_PYTHON), str(runner), 'validate', '--package', str(skill.parent),
                                 '--json', '--agents-home', str(home)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, check=False, timeout=20)
        payload = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        errors.append(f"{skill}: project skill validation is unavailable: {type(exc).__name__}")
        return
    reported = payload.get('errors') if isinstance(payload, dict) else None
    if not isinstance(reported, list) or not all(isinstance(error, str) for error in reported):
        errors.append(f"{skill}: project skill validator returned an invalid contract")
        return
    if result.returncode or reported:
        detail = '; '.join(reported) or result.stderr.strip() or 'validator failed without errors'
        errors.append(f"{skill}: skill validation failed: {detail}")


def validate_workspace(root: Path, errors: list[str], skills_root: Path | None = None, *, agents_home: Path | None = None,
                       shared: bool = False, allowed_roots=None, logical_root: Path | None = None, logical_roots=None,
                       shared_paths=None, exclude=()) -> None:
    allowed = allowed_roots if allowed_roots is not None else [root]
    from health import Inventory, SKIP_DIRS, metadata_target
    from helpers.document_indexes import discover_indexes, inspect_indexes
    inventory = Inventory(logical_roots)
    inventory.allowed = {Path(path) for path in allowed}
    inventory.allowed.update(path.resolve() for path in tuple(inventory.allowed))
    inventory.shared_paths = set(shared_paths or ())
    source_root = Path(os.path.abspath(logical_root or root))

    def source_target(path):
        if not metadata_target(path):
            return False
        try:
            relative = inventory.logical(path).relative_to(source_root).as_posix()
        except ValueError:
            return True
        return not excluded_path(relative, exclude)

    discover_indexes(logical_root or root, inventory, skip_dirs=SKIP_DIRS, target_filter=source_target)
    inspect_indexes(inventory)
    errors.extend('%s:%s: %s' % (item['path'], item['line'], item['message']) for item in inventory.errors)
    owned_documents = {physical: logical for graph in inventory.document_indexes.values()
                       for physical, logical in graph.documents.items()}
    checked_documents = set()
    for physical, logical in sorted(owned_documents.items()):
        validate_links(physical, errors, allowed_roots=allowed, logical_path=logical,
                       logical_roots=logical_roots, shared_paths=shared_paths, checked_documents=checked_documents)
    entries = {entry.name for entry in root.iterdir()} if root.is_dir() else set()
    for name in ("AGENTS.md", "AGENTS.override.md", "AGENTS.MD"):
        document = root / name
        if name in entries and document.is_file():
            if not shared and name != 'AGENTS.md':
                errors.append(f"{document}: project content contract permits only AGENTS.md")
            else:
                validate_links(document, errors, allowed_roots=allowed,
                               logical_path=(logical_root / name) if logical_root else None,
                               logical_roots=logical_roots, shared_paths=shared_paths, checked_documents=checked_documents)
    legacy_client = root / '.claude'
    if not shared and '.claude' in entries:
        errors.append(f"{legacy_client}: project content contract forbids client-specific files")
    if not shared:
        for current, directories, files in os.walk(root):
            directory = Path(current)
            for name in ('AGENTS.override.md', 'AGENTS.MD'):
                if (name in files and directory != root
                        and not excluded_path((directory / name).relative_to(root).as_posix(), exclude)):
                    errors.append(f"{directory / name}: project content contract permits only AGENTS.md")
            if ('.claude' in directories and (directory == root
                    or not excluded_path((directory / '.claude').relative_to(root).as_posix(), exclude))):
                errors.append(f"{directory / '.claude'}: project content contract forbids client-specific files")
            directories[:] = [name for name in directories if name not in {'.git', 'node_modules', '.venv', 'venv',
                                                                            '__pycache__', 'history', 'artifacts'}
                              and not excluded_path((directory / name).relative_to(root).as_posix(), exclude)]
    skills = skills_root if skills_root is not None else root / ".agents" / "skills"
    for link in (root / ".agents" / "skills", skills):
        if link.is_symlink() and not link.exists():
            errors.append(f"{link}: broken symbolic link")
    if skills.is_dir():
        for child in sorted(skills.iterdir()):
            if child.is_dir():
                skill = child / "SKILL.md"
                if not skill.is_file():
                    errors.append(f"{child}: skill package lacks SKILL.md")
                else:
                    validate_skill(skill, errors, agents_home=agents_home, allowed_roots=allowed)
            elif child.name not in SKILL_SERVICE_FILES:
                errors.append(f"{child}: unexpected file in skills directory")


def validate_shared_roles(root: Path, errors: list[str]) -> None:
    for role in required_role_paths(root):
        if not role.is_file():
            errors.append(f"{role}: required shared role is unavailable")


def validate_generated_clients(root: Path, errors: list[str]) -> None:
    generator = root / 'bin' / 'generate-clients'
    if not PROJECT_SKILLS_PYTHON.is_file() or not os.access(PROJECT_SKILLS_PYTHON, os.X_OK):
        errors.append(f"{root}: generated client checker Python is unavailable: {PROJECT_SKILLS_PYTHON}")
        return
    if not generator.is_file() or not os.access(generator, os.R_OK):
        errors.append(f"{root}: generated client checker is unavailable: {generator}")
        return
    try:
        result = subprocess.run([str(PROJECT_SKILLS_PYTHON), str(generator), '--check', '--agents-home', str(root)],
                                capture_output=True, text=True, check=False, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        errors.append(f"{root}: generated client checker is unavailable: {type(exc).__name__}")
        return
    if result.returncode:
        errors.append(f"{root}: generated client files are invalid: {(result.stderr or result.stdout).strip()}")


def canonical_hook_command(command: str, root: Path) -> str:
    try:
        words = command_words(expand_hook_command(command, root))
    except ValueError:
        return command
    if not words:
        return command
    first = os.path.expanduser(words[0])
    if Path(first).is_absolute() or "/" in first:
        return str((Path(first) if Path(first).is_absolute() else root / first).resolve())
    return " ".join(words)


def expand_hook_command(command: str, root: Path) -> str:
    """Resolve the project root the app hook provider passes as $CLAUDE_PROJECT_DIR."""
    rooted = re.sub(r"\$\{CLAUDE_PROJECT_DIR\}|\$CLAUDE_PROJECT_DIR(?![A-Za-z0-9_])", str(root), command)
    return os.path.expandvars(rooted)


def hook_commands(hooks: Path, root: Path, errors: list[str], client: str, *,
                  allowed_roots=None, registrations=None) -> set[tuple[str, str]]:
    if not hooks.is_file():
        return set()
    from health import metadata_target
    allowed = allowed_roots if allowed_roots is not None else [root]
    if not metadata_target(hooks.resolve()) or not _allowed_target(hooks, allowed, None):
        errors.append(f"{hooks}: hook settings are outside allowed configuration roots")
        return set()
    try:
        payload = json.loads(hooks.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError) as exc:
        errors.append(f"{hooks}: invalid hook metadata: {exc}")
        return set()
    if not isinstance(payload, dict):
        errors.append(f"{hooks}: hooks must be an object")
        return set()
    events = payload.get("hooks")
    if events is None:
        return set()
    if not isinstance(events, dict):
        errors.append(f"{hooks}: hooks must be an object")
        return set()
    seen: set[tuple[str, str]] = set()
    for event, groups in events.items():
        if not isinstance(groups, list):
            errors.append(f"{hooks}: {event} must be a list")
            continue
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                errors.append(f"{hooks}: {event} has an invalid hook group")
                continue
            for hook in group["hooks"]:
                command = hook.get("command") if isinstance(hook, dict) else None
                if not isinstance(command, str):
                    errors.append(f"{hooks}: {event} hook has no command")
                    continue
                if registrations is not None:
                    registrations.append((event, group.get('matcher'), hook.get('type'), command))
                key = (event, canonical_hook_command(command, root))
                if key in seen:
                    errors.append(f"{hooks}: duplicate {client} hook registration for {event}: {command}")
                seen.add(key)
                problem = command_is_available(expand_hook_command(command, root), root)
                if problem:
                    errors.append(f"{hooks}: {event}: {problem}")
    return seen


def required_common_hook_commands(hooks: Path, root: Path, errors: list[str], *,
                                   allowed_roots=None) -> set[tuple[str, str]]:
    """Validate the installed shared client hook registrations, not project hooks."""
    records = []
    registered = hook_commands(hooks, root, errors, "common", allowed_roots=allowed_roots,
                               registrations=records)
    for event, command in REQUIRED_COMMON_HOOKS.items():
        expected = shlex.split(expand_hook_command(command, root))
        matches = []
        for actual_event, matcher, kind, actual_command in records:
            if actual_event != event:
                continue
            try:
                words = shlex.split(expand_hook_command(actual_command, root))
            except ValueError:
                words = []
            matches.append(kind == 'command' and matcher == REQUIRED_COMMON_MATCHERS.get(event)
                           and words == expected)
        if not matches or not all(matches):
            errors.append(f"{hooks}: missing required common hook registration for {event}: {command}")
        script = root / 'hooks' / Path(canonical_hook_command(command, root)).name
        if not script.is_file() or not os.access(script, os.X_OK):
            errors.append(f"{script}: required common hook script is unavailable")
    return registered


def validate_hooks(root: Path, errors: list[str], general: set[tuple[str, str]] | None = None,
                   require_common: bool = False, *, allowed_roots=None) -> set[tuple[str, str]]:
    allowed = allowed_roots if allowed_roots is not None else [root]
    common_path = root / "hooks" / "hooks.json"
    return (required_common_hook_commands(common_path, root, errors, allowed_roots=allowed)
            if require_common else hook_commands(common_path, root, errors, "common", allowed_roots=allowed))


def validate_registry(registry: dict, errors: list[str], selected_root: str | None = None,
                      content_root: Path | None = None, agent_content_root: Path | None = None) -> None:
    agents_root = os.path.realpath(Path.home() / ".agents")
    general_root = agent_content_root if agent_content_root is not None else Path(agents_root)
    allowed = {Path(path) for path in registry['gates']}
    allowed.add(general_root)
    mappings = {}
    if agent_content_root is not None:
        mappings[Path(agents_root)] = agent_content_root
        allowed.add(agent_content_root)
    if selected_root is not None and content_root is not None:
        mappings[Path(selected_root)] = content_root
        allowed.add(content_root)
    general = validate_hooks(general_root, errors, require_common=True, allowed_roots=allowed) if agents_root in registry["gates"] else set()
    for configured_root, entry in registry["gates"].items():
        if selected_root is not None and configured_root != selected_root:
            continue
        if configured_root == agents_root and agent_content_root is not None:
            root = agent_content_root
        elif configured_root == selected_root and content_root is not None:
            root = content_root
        else:
            root = Path(configured_root)
        shared_paths = [Path(configured_root) / value for value in entry.get('shared_paths', [])
                        + entry.get('optional_shared_paths', [])]
        allowed.update(path.resolve() for path in shared_paths)
        if not root.is_dir():
            errors.append(f"{configured_root}: root directory is unavailable")
            continue
        git = subprocess.run(["/usr/bin/git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, env=runtime_environment()).returncode == 0
        if entry["kind"] == "git" and not git:
            errors.append(f"{configured_root}: git profile root is not a Git worktree")
        if entry["kind"] != "git" and git:
            errors.append(f"{configured_root}: {entry['kind']} profile root must not be a Git worktree")
        for field in ("command", "prepare"):
            command = entry.get(field)
            if command:
                problem = command_is_available(command, root)
                if problem:
                    errors.append(f"{configured_root}: {field}: {problem}")
        for name, addon in entry["addons"].items():
            problem = command_is_available(addon["command"], root)
            if problem:
                errors.append(f"{configured_root}: addon {name}: {problem}")
        for dependency in entry["dependencies"] + entry.get('shared_paths', []):
            target = Path(dependency) if os.path.isabs(dependency) else root / dependency
            if not target.exists():
                errors.append(f"{configured_root}: missing dependency {dependency}")
        if configured_root == agents_root:
            validate_shared_roles(root, errors)
            validate_generated_clients(root, errors)
            validate_workspace(root, errors, skills_root=root / 'skills', agents_home=root, shared=True, allowed_roots=allowed,
                               logical_root=Path(configured_root), logical_roots=mappings, shared_paths=shared_paths,
                               exclude=entry.get('exclude', ()))
        elif entry["kind"] in {"workspace", "git"}:
            validate_workspace(root, errors, agents_home=general_root, allowed_roots=allowed,
                               logical_root=Path(configured_root), logical_roots=mappings, shared_paths=shared_paths,
                               exclude=entry.get('exclude', ()))
        if configured_root != agents_root:
            validate_hooks(root, errors, general, allowed_roots=allowed)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--registry", type=Path)
    parser.add_argument("--root", type=Path, help="configured registry root to validate")
    parser.add_argument("--content-root", type=Path, help="snapshot copy whose workspace files are validated")
    parser.add_argument("--agent-content-root", type=Path, help="materialized ~/.agents snapshot for its profile")
    parser.add_argument('--health', action='store_true', help='also check live structural dependencies; not a product test')
    args = parser.parse_args()
    try:
        registry = load_registry(args.registry)
    except ConfigurationError as exc:
        print(exc, file=sys.stderr)
        return 1
    errors: list[str] = []
    selected_root = os.path.realpath(args.root) if args.root else None
    if selected_root and selected_root not in registry["gates"]:
        errors.append(f"{args.root}: no configured profile")
    elif selected_root:
        if args.content_root is not None and not args.content_root.is_dir():
            errors.append(f"{args.content_root}: content root is not a directory")
        else:
            validate_registry(registry, errors, selected_root, args.content_root, args.agent_content_root)
    else:
        validate_registry(registry, errors, agent_content_root=args.agent_content_root)
    if args.health:
        import health
        result = health.check(Path.home() / '.agents', args.registry or Path.home() / '.agents/gates.json',
                              root=args.root, content_root=args.content_root)
        errors.extend('%s:%s: %s' % (item['path'], item.get('line', 0), item['message']) for item in result['errors'])
    if errors:
        print("invalid gate configuration:", *[f"- {error}" for error in errors], sep="\n", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
