"""Strict loader for the shared gate registry."""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import shlex
import subprocess
from pathlib import Path
from typing import Any

from git_environment import git_environment


KINDS = {"git", "files", "workspace"}
GIT_MODES = {"working", "staged", "head"}
ENVIRONMENT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
RUNTIME_PATHS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")
REQUIRED_ROLES = {
    "kimi": ("explorer.md", "worker.md", "reviewer.md", "architect.md"),
}


class ConfigurationError(ValueError):
    """The registry is present but cannot safely be used."""


def required_role_paths(agents_home: Path) -> tuple[Path, ...]:
    """Return the shared role-card paths required by the installed clients."""
    root = Path(agents_home) / "agents"
    return tuple(root / client / name for client, names in REQUIRED_ROLES.items() for name in names)


def _error(errors: list[str], root: str, message: str) -> None:
    errors.append(f"{root}: {message}")


def _relative_path(value: Any) -> bool:
    if not isinstance(value, str) or not value or os.path.isabs(value):
        return False
    parts = Path(value).parts
    return bool(parts) and all(part not in {".", ".."} for part in parts)


def trusted_home_tool_check(value: Any) -> bool:
    """Only the shared commit guard may be dispatched outside a repository."""
    target = Path.home() / '.agents/hooks/commit/pre-commit-check.sh'
    return isinstance(value, str) and value == str(target) and target.resolve() == target


def _path(value: Any) -> bool:
    if _relative_path(value):
        return True
    return isinstance(value, str) and os.path.isabs(value) and len(Path(value).parts) > 1 and ".." not in Path(value).parts


def _prefix(value: Any) -> bool:
    return _relative_path(value) and not any(character in value for character in "*?[")


def runtime_environment(environment: dict[str, str] | None = None) -> dict[str, str]:
    """Return the deterministic PATH used by gate execution and validation."""
    result = git_environment(environment)
    # App hooks and command tools inherit different shell environments. Execute
    # checks in the same environment for either caller.
    paths = [*RUNTIME_PATHS, str(Path.home() / "go/bin"), str(Path.home() / ".cargo/bin"),
             str(Path.home() / ".nvm/versions/node/v22.18.0/bin")]
    result["PATH"] = ":".join(dict.fromkeys(path for path in paths if path))
    result['LANG'] = 'en_US.UTF-8'
    result['LC_ALL'] = 'en_US.UTF-8'
    result["PYTHONDONTWRITEBYTECODE"] = "1"
    return result


def tool_path(command: str, environment: dict[str, str] | None = None) -> str | None:
    """Find a command in the same deterministic PATH as gate execution."""
    return shutil.which(command, path=runtime_environment(environment)["PATH"])


def excluded_path(path: str, exclude) -> bool:
    """Match a declared relative path prefix, including its descendants."""
    return any(path == item or path.startswith(item + "/") for item in exclude)


def snapshot_excludes(entry: dict[str, Any]) -> list[str]:
    return list(dict.fromkeys(entry.get('exclude', []) + entry.get('shared_paths', []) + entry.get('optional_shared_paths', [])))


def _string_list(entry: dict[str, Any], field: str, root: str, errors: list[str], validator) -> None:
    value = entry.get(field, [])
    if not isinstance(value, list) or not all(validator(item) for item in value):
        _error(errors, root, f"{field} must be a list of valid strings")


def _validate_entry(root: Any, entry: Any, errors: list[str]) -> None:
    label = root if isinstance(root, str) else repr(root)
    if not isinstance(root, str) or not os.path.isabs(root):
        _error(errors, label, "root must be an absolute path")
    if not isinstance(entry, dict):
        _error(errors, label, "profile must be an object")
        return

    allowed = {"kind", "command", "timeout", "shared_paths", "dependencies", "environment",
               "prepare", "resource", "addons", "mode", "exclude", "mutable_paths",
               "optional_shared_paths", "pre_tool_check"}
    unknown = sorted(set(entry) - allowed)
    if unknown:
        _error(errors, label, "unknown fields: " + ", ".join(unknown))
    kind = entry.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        _error(errors, label, "kind must be git, files, or workspace")
    if not isinstance(entry.get("command"), str) or not entry.get("command", "").strip():
        _error(errors, label, "command must be a non-empty string")
    timeout = entry.get("timeout")
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        _error(errors, label, "timeout must be a positive integer")
    mode = entry.get("mode", "working")
    if not isinstance(mode, str) or mode not in GIT_MODES:
        _error(errors, label, "mode must be working, staged, or head")
    elif isinstance(kind, str) and kind in {"files", "workspace"} and mode != "working":
        _error(errors, label, "files and workspace profiles only support working mode")
    if "prepare" in entry and (not isinstance(entry["prepare"], str) or not entry["prepare"].strip()):
        _error(errors, label, "prepare must be a non-empty string")
    if "resource" in entry and (not isinstance(entry["resource"], str) or not entry["resource"].strip()):
        _error(errors, label, "resource must be a non-empty string")
    tool_check = entry.get('pre_tool_check')
    if tool_check is not None:
        if (not isinstance(tool_check, dict) or set(tool_check) != {'path', 'timeout'}
                or not (_relative_path(tool_check.get('path'))
                        or trusted_home_tool_check(tool_check.get('path')))
                or not isinstance(tool_check.get('timeout'), int) or isinstance(tool_check.get('timeout'), bool)
                or tool_check['timeout'] <= 0):
            _error(errors, label, 'pre_tool_check must name a relative repository check or the canonical home commit check with positive timeout')
    _string_list(entry, "shared_paths", label, errors, _relative_path)
    _string_list(entry, 'optional_shared_paths', label, errors, _relative_path)
    if isinstance(entry.get('optional_shared_paths', []), list) and isinstance(entry.get('shared_paths', []), list):
        if any(path in entry.get('shared_paths', []) for path in entry.get('optional_shared_paths', [])):
            _error(errors, label, 'shared inputs cannot be both required and optional')
    _string_list(entry, "mutable_paths", label, errors, _relative_path)
    if isinstance(entry.get('mutable_paths', []), list) and isinstance(entry.get('shared_paths', []), list):
        if any(path not in entry.get('shared_paths', []) for path in entry.get('mutable_paths', [])):
            _error(errors, label, 'mutable_paths must name explicitly shared output paths')
    _string_list(entry, "dependencies", label, errors, _path)
    _string_list(entry, "environment", label, errors,
                 lambda item: isinstance(item, str) and bool(ENVIRONMENT_NAME.fullmatch(item)))
    _string_list(entry, "exclude", label, errors, _prefix)
    addons = entry.get("addons", {})
    if not isinstance(addons, dict):
        _error(errors, label, "addons must be an object")
    else:
        for name, addon in addons.items():
            if not isinstance(name, str) or not name:
                _error(errors, label, "addon names must be non-empty strings")
                continue
            if not isinstance(addon, dict) or set(addon) != {"command", "timeout"}:
                _error(errors, label, f"addon {name!r} must contain only command and timeout")
                continue
            if not isinstance(addon["command"], str) or not addon["command"].strip():
                _error(errors, label, f"addon {name!r} command must be non-empty")
            if not isinstance(addon["timeout"], int) or isinstance(addon["timeout"], bool) or addon["timeout"] <= 0:
                _error(errors, label, f"addon {name!r} timeout must be positive")


def load_json(path: str | Path) -> Any:
    """Read configuration JSON without silently accepting duplicate keys."""
    registry_path = Path(path)
    try:
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ConfigurationError(f"duplicate JSON object key: {key!r}")
                result[key] = value
            return result
        payload = json.loads(registry_path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    except (OSError, json.JSONDecodeError, ConfigurationError) as exc:
        raise ConfigurationError(f"cannot read {registry_path}: {exc}") from exc
    return payload


def load_skill_scopes(path: str | Path) -> list[tuple[str, str, list[str]]]:
    data = load_json(path)
    if (not isinstance(data, dict) or set(data) != {'version', 'scopes'}
            or type(data.get('version')) is not int or data.get('version') != 1 or not isinstance(data.get('scopes'), list)):
        raise ConfigurationError('manifest must contain version 1 and scopes')
    scopes = []
    seen = set()
    for entry in data['scopes']:
        if not isinstance(entry, dict) or set(entry) - {'cwd', 'git_common_dir', 'skills'}:
            raise ConfigurationError('invalid scope entry')
        kinds = [key for key in ('cwd', 'git_common_dir') if key in entry]
        if len(kinds) != 1 or not isinstance(entry[kinds[0]], str) or not os.path.isabs(entry[kinds[0]]):
            raise ConfigurationError('scope needs one absolute identity')
        skills = entry.get('skills')
        if (not isinstance(skills, list) or not skills
                or any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', name) for name in skills)
                or len(set(skills)) != len(skills)):
            raise ConfigurationError('scope has unsafe or duplicate skill name')
        identity = (kinds[0], os.path.realpath(entry[kinds[0]]))
        if identity in seen:
            raise ConfigurationError('duplicate scope identity: ' + identity[1])
        seen.add(identity)
        scopes.append((identity[0], identity[1], skills))
    return scopes


def load_registry(path: str | Path | None = None) -> dict[str, Any]:
    """Load and normalize a v2 registry, reporting every schema error at once."""
    registry_path = Path(path) if path is not None else Path(
        os.environ.get("AGENTS_GATES", str(Path.home() / ".agents" / "gates.json"))
    )
    payload = load_json(registry_path)
    errors: list[str] = []
    if not isinstance(payload, dict):
        raise ConfigurationError("registry must be an object")
    if payload.get("version") != 2:
        errors.append("version must be 2")
    if set(payload) != {"version", "gates"}:
        errors.append("registry must contain only version and gates")
    gates = payload.get("gates")
    if not isinstance(gates, dict):
        errors.append("gates must be an object")
        gates = {}
    for root, entry in gates.items():
        _validate_entry(root, entry, errors)
    canonical_roots: dict[str, str] = {}
    for root in gates:
        if isinstance(root, str) and os.path.isabs(root):
            canonical = os.path.realpath(root)
            if canonical in canonical_roots:
                errors.append(f"duplicate canonical root: {root} and {canonical_roots[canonical]}")
            else:
                canonical_roots[canonical] = root
    if errors:
        raise ConfigurationError("invalid gate registry:\n- " + "\n- ".join(errors))
    normalized = copy.deepcopy(payload)
    normalized["gates"] = {os.path.realpath(root): entry for root, entry in normalized["gates"].items()}
    for entry in normalized["gates"].values():
        entry.setdefault("mode", "working")
        entry.setdefault("shared_paths", [])
        entry.setdefault('optional_shared_paths', [])
        entry.setdefault('mutable_paths', [])
        entry.setdefault("dependencies", [])
        entry.setdefault("environment", [])
        entry.setdefault("exclude", [])
        entry.setdefault("addons", {})
    return normalized


def _canonical_git_root(root: str) -> str | None:
    result = subprocess.run(["/usr/bin/git", "-C", root, "worktree", "list", "--porcelain", "-z"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, env=git_environment())
    if result.returncode:
        return None
    for record in result.stdout.split(b"\0"):
        if record.startswith(b"worktree "):
            return os.path.realpath(os.fsdecode(record.removeprefix(b"worktree ")))
    return None


def resolve(root: str | Path, path: str | Path | None = None) -> dict[str, Any] | None:
    """Resolve a root to its profile, including a linked external Git worktree."""
    registry = load_registry(path)
    requested = os.path.realpath(os.fspath(root))
    entry = registry["gates"].get(requested)
    configured_root = requested
    if entry is None:
        configured_root = _canonical_git_root(requested) or requested
        entry = registry["gates"].get(configured_root)
    if entry is None:
        return None
    resolved = copy.deepcopy(entry)
    resolved["configured_root"] = configured_root
    resolved["root"] = requested
    return resolved
