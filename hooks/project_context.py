"""Read-only project context and skill packages shared by the two clients.

Only runtime debris (.git, __pycache__, .DS_Store and *.pyc) is omitted from
package digests. Every other file, mode, directory and raw symlink participates.
No body cache or current-project singleton is maintained by this module.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from typing import Any

sys.dont_write_bytecode = True
HOOKS_DIR = Path(__file__).resolve().parent
if str(HOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(HOOKS_DIR))

from helpers.config import ConfigurationError, load_skill_scopes
from helpers.documents import document_references, reference_target
from git_environment import git_environment


DEFAULT_AGENTS_HOME = HOOKS_DIR.parent
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)


class ProjectContextError(ValueError):
    """The requested context or package cannot be read unambiguously."""


def _real(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _json_hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _signature(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _read_bytes(path: Path, expected: tuple[int, ...] | None = None) -> bytes:
    """Read a regular file without following a replaced final symlink."""
    before = path.lstat()
    signature = _signature(before)
    if expected is not None and signature != expected:
        raise ProjectContextError(f"package changed while reading: {path}")
    if not stat.S_ISREG(before.st_mode):
        raise ProjectContextError(f"not a regular file: {path}")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(descriptor, "rb") as stream:
        if _signature(os.fstat(stream.fileno())) != signature:
            raise ProjectContextError(f"file changed while opening: {path}")
        data = stream.read()
        after = _signature(os.fstat(stream.fileno()))
    if after != signature or _signature(path.lstat()) != signature:
        raise ProjectContextError(f"file changed while reading: {path}")
    return data


def _ignored(name: str) -> bool:
    return name in {".git", "__pycache__", ".DS_Store"} or name.endswith(".pyc")


def _inventory(root: Path) -> dict[str, tuple[tuple[int, ...], str | None]]:
    """Snapshot physical topology; symlinks are validated but never traversed."""
    result: dict[str, tuple[tuple[int, ...], str | None]] = {}

    def visit(path: Path) -> None:
        info = path.lstat()
        relative = path.relative_to(root).as_posix()
        link = os.readlink(path) if stat.S_ISLNK(info.st_mode) else None
        result[relative] = (_signature(info), link)
        if stat.S_ISLNK(info.st_mode):
            try:
                target = path.resolve(strict=True)
            except (OSError, RuntimeError) as error:
                raise ProjectContextError(f"broken or cyclic package symlink: {path}: {error}") from error
            if not _inside(target, root):
                raise ProjectContextError(f"package symlink escapes original root: {path}")
            if any(_ignored(part) for part in target.relative_to(root).parts):
                raise ProjectContextError(f"package symlink targets ignored runtime debris: {path}")
            # A link to one of its parent directories forms a recursive tree.
            if target == path.parent or target in path.parents:
                raise ProjectContextError(f"cyclic package directory symlink: {path}")
        elif stat.S_ISDIR(info.st_mode):
            for child in sorted(path.iterdir(), key=lambda item: item.name):
                if not _ignored(child.name):
                    visit(child)
        elif not stat.S_ISREG(info.st_mode):
            raise ProjectContextError(f"unsupported special file in package: {path}")

    visit(root)
    completed: set[Path] = set()

    def check_cycles(directory: Path, ancestors: set[Path]) -> None:
        if directory in ancestors:
            raise ProjectContextError(f"cyclic package directory symlink: {directory}")
        if directory in completed:
            return
        for child in directory.iterdir():
            if not _ignored(child.name) and child.is_dir():
                target = child.resolve(strict=True)
                if not _inside(target, root):
                    raise ProjectContextError(f"package symlink escapes original root: {child}")
                check_cycles(target, ancestors | {directory})
        completed.add(directory)

    check_cycles(root, set())
    return result


def _yaml_mapping(text: str, label: str) -> dict:
    # The hook can be imported by system Python. Only package validation requires
    # PyYAML, supplied by the absolute interpreter used by project-skills.
    try:
        import yaml
    except ImportError as error:
        raise ProjectContextError("PyYAML is required; use /opt/homebrew/bin/python3") from error

    class UniqueLoader(yaml.SafeLoader):
        pass

    def mapping(loader, node, deep=False):
        loader.flatten_mapping(node)
        value = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ProjectContextError(f"{label}: YAML mapping keys must be strings")
            if key in value:
                raise ProjectContextError(f"{label}: duplicate YAML key: {key}")
            value[key] = loader.construct_object(value_node, deep=deep)
        return value

    UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
    try:
        result = yaml.load(text, Loader=UniqueLoader)
    except yaml.YAMLError as error:
        raise ProjectContextError(f"{label}: invalid YAML: {error}") from error
    if not isinstance(result, dict):
        raise ProjectContextError(f"{label}: YAML must be a mapping")
    return result


def _metadata(text: str, root: Path) -> dict:
    frontmatter = FRONTMATTER.match(text)
    if frontmatter is None:
        raise ProjectContextError(f"{root / 'SKILL.md'}: missing YAML frontmatter")
    metadata = _yaml_mapping(frontmatter.group(1), str(root / "SKILL.md"))
    unknown = set(metadata) - {"name", "description", "license", "compatibility", "metadata"}
    if unknown:
        raise ProjectContextError(f"{root}: unsupported skill fields: {', '.join(sorted(unknown))}")
    name = metadata.get("name")
    if not isinstance(name, str) or not 1 <= len(name) <= 64 or not NAME.fullmatch(name):
        raise ProjectContextError(f"{root}: name must be lowercase kebab-case, 1–64 characters")
    if name != root.name:
        raise ProjectContextError(f"{root}: name {name!r} must match original package directory")
    description = metadata.get("description")
    if not isinstance(description, str) or not description.strip() or len(description) > 1024:
        raise ProjectContextError(f"{root}: description must be a nonempty string of at most 1024 characters")
    for field, limit in (("license", None), ("compatibility", 500)):
        if field in metadata and (not isinstance(metadata[field], str)
                                  or limit is not None and (not metadata[field].strip()
                                                            or len(metadata[field]) > limit)):
            raise ProjectContextError(f"{root}: invalid {field}")
    if "metadata" in metadata and (not isinstance(metadata["metadata"], dict)
                                   or not all(isinstance(key, str) and isinstance(value, str)
                                              for key, value in metadata["metadata"].items())):
        raise ProjectContextError(f"{root}: metadata must map strings to strings")
    if re.search(r"!`|\$ARGUMENTS\b|\$\{CLAUDE_SKILL_DIR\}", text):
        raise ProjectContextError(f"{root}: executable Markdown or client argument substitution is unsupported")
    return metadata


def _interface(text: str, root: Path) -> bool:
    data = _yaml_mapping(text, str(root / "agents/openai.yaml"))
    if set(data) - {"interface", "policy"}:
        raise ProjectContextError(f"{root}: unsupported agents/openai.yaml fields")
    interface = data.get("interface", {})
    allowed = {"display_name", "short_description", "icon_small", "icon_large", "brand_color", "default_prompt"}
    if (not isinstance(interface, dict) or set(interface) - allowed
            or any(not isinstance(value, str) for value in interface.values())):
        raise ProjectContextError(f"{root}: interface must contain supported string fields only")
    policy = data.get("policy", {})
    if (not isinstance(policy, dict) or set(policy) - {"allow_implicit_invocation"}
            or "allow_implicit_invocation" in policy and type(policy["allow_implicit_invocation"]) is not bool):
        raise ProjectContextError(f"{root}: unsupported invocation policy")
    for field in ("icon_small", "icon_large"):
        if interface.get(field):
            _local_resource(interface[field], root / "SKILL.md")
    return policy.get("allow_implicit_invocation", True)


def _local_resource(value: str, document: Path) -> None:
    parts = reference_target(value)
    if parts is None or not parts[0]:
        return
    target = Path(parts[0]).expanduser()
    if not target.is_absolute():
        target = document.parent / target
    # Existence checks do not read external documents or secrets. Their content
    # belongs to their own scope, not to this package's digest.
    try:
        target.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ProjectContextError(f"{document}: missing or broken local resource: {value}") from error


def _resources(text: str, document: Path) -> None:
    # The shared parser skips code examples and supports reference definitions.
    # Normalize image markers to reuse those rules for resource images as well.
    links = re.sub(r"(?<!\\)!\[", "[", text)
    for reference in document_references(links, document):
        _local_resource(reference.target, document)


def _validate(path: str | Path) -> tuple[dict, str | None]:
    requested = Path(path).expanduser().absolute()
    record: dict[str, Any] = {"path": str(requested), "original_root": None,
                             "entry_path": None, "metadata": None, "name": None,
                             "description": None, "package_sha256": None,
                             "implicit_allowed": True, "errors": []}
    try:
        root = requested.resolve(strict=True)
        record.update(original_root=str(root), entry_path=str(root / "SKILL.md"))
        if not root.is_dir():
            raise ProjectContextError(f"package is not a directory: {requested}")
        inventory = _inventory(root)
        blobs: dict[str, bytes] = {}
        digest = hashlib.sha256()
        for relative, (signature, link) in sorted(inventory.items()):
            mode = signature[2]
            header = [relative, stat.S_IFMT(mode), stat.S_IMODE(mode), link]
            digest.update(json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode())
            digest.update(b"\0")
            if stat.S_ISREG(mode):
                data = _read_bytes(root / relative, signature)
                digest.update(len(data).to_bytes(8, "big"))
                digest.update(data)
                blobs[relative] = data
        entry = root / "SKILL.md"
        resolved_entry = entry.resolve(strict=True)
        if not _inside(resolved_entry, root):
            raise ProjectContextError(f"SKILL.md escapes package: {entry}")
        text = blobs[resolved_entry.relative_to(root).as_posix()].decode("utf-8")
        metadata = _metadata(text, root)
        implicit = True
        ui_path = root / "agents/openai.yaml"
        if ui_path.exists():
            implicit = _interface(blobs[ui_path.resolve().relative_to(root).as_posix()].decode("utf-8"), root)
        for relative, data in blobs.items():
            if relative.endswith(".md"):
                _resources(data.decode("utf-8"), root / relative)
        if inventory != _inventory(root) or requested.resolve(strict=True) != root:
            raise ProjectContextError(f"package changed while reading: {requested}")
        record.update(metadata=metadata, name=metadata["name"], description=metadata["description"],
                      package_sha256=digest.hexdigest(), implicit_allowed=implicit)
        return record, text
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        record["errors"].append(f"{requested}: {error}")
        return record, None


def validate_package(path: str | Path) -> dict:
    """Return package metadata, full digest and an errors list; never raise for input errors."""
    return _validate(path)[0]


def _git(cwd: Path, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/usr/bin/git", "-C", str(cwd), *arguments],
                          env=git_environment(), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=False)


def _git_roots(cwd: Path) -> tuple[Path, Path, Path | None]:
    top = _git(cwd, "rev-parse", "--show-toplevel")
    if top.returncode:
        if any((owner / ".git").exists() or (owner / ".git").is_symlink() for owner in (cwd, *cwd.parents)):
            raise ProjectContextError(f"cannot discover Git root: {os.fsdecode(top.stderr).strip()}")
        return cwd, cwd, None
    active = _real(os.fsdecode(top.stdout).strip())
    common = _git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    worktrees = _git(cwd, "worktree", "list", "--porcelain", "-z")
    if common.returncode or worktrees.returncode:
        raise ProjectContextError(f"cannot discover Git worktrees for {cwd}")
    canonical = None
    for record in worktrees.stdout.split(b"\0"):
        if record.startswith(b"worktree "):
            canonical = _real(os.fsdecode(record.removeprefix(b"worktree ")))
            break
    if canonical is None:
        raise ProjectContextError(f"Git worktree list has no canonical checkout: {cwd}")
    return active, canonical, _real(os.fsdecode(common.stdout).strip())


def _ancestors(root: Path) -> list[Path]:
    home = Path.home().resolve()
    # tempfile.gettempdir() probes candidate directories by creating files. This
    # discovery path must remain read-only, including on a fresh interpreter.
    temporary = Path(os.environ.get("TMPDIR", "/tmp")).resolve()
    for parent in root.parents:
        if parent.name == "T" and str(parent).startswith("/private/var/folders/"):
            temporary = parent
            break
    boundary = home if _inside(root, home) else temporary if _inside(root, temporary) else None
    generic = {Path("/"), Path("/Users"), Path("/home"), Path("/Volumes"),
               Path("/private"), Path("/var"), Path("/private/var"),
               Path("/tmp"), Path("/private/tmp"), home, home / "Projects"}
    result = []
    for parent in root.parents:
        if parent == boundary:
            break
        if parent not in generic:
            result.append(parent)
    return list(reversed(result))


def _project_chain(active: Path, cwd: Path) -> list[Path]:
    if not _inside(cwd, active):
        raise ProjectContextError(f"cwd {cwd} is outside active root {active}")
    relative = cwd.relative_to(active)
    return [active, *(active.joinpath(*relative.parts[:index]) for index in range(1, len(relative.parts) + 1))]


def _instruction(owner: Path, kind: str, seen: set[Path], errors: list[str],
                 fingerprints: list[dict], *, active_root: Path) -> dict | None:
    names = {path.name for path in owner.iterdir()}
    if "AGENTS.MD" in names:
        errors.append(f"{owner / 'AGENTS.MD'}: migrate legacy filename to AGENTS.md")
    for name in ("AGENTS.override.md", "AGENTS.md"):
        path = owner / name
        if name not in names:
            continue
        try:
            original = path.resolve(strict=True)
            if original in seen:
                return None
            boundary = active_root if kind == "project" else owner
            if not _inside(original, boundary):
                raise ProjectContextError("instruction source leaves applicable scope")
            if original != path:
                source_root, _, source_common = _git_roots(original.parent)
                owner_root, _, owner_common = _git_roots(owner)
                if ((source_root if source_common else None)
                        != (owner_root if owner_common else None)):
                    raise ProjectContextError("instruction symlink crosses a Git checkout boundary")
            data = _read_bytes(original)
            if not data.strip():
                if name == "AGENTS.md":
                    errors.append(f"{path}: instruction file is empty")
                continue
            seen.add(original)
            fingerprints.append({"path": str(path), "original": str(original),
                                 "sha256": hashlib.sha256(data).hexdigest()})
            return {"path": str(path), "kind": kind}
        except (OSError, ValueError, RuntimeError) as error:
            errors.append(f"{path}: {error}")
            return None
    return None


def _scope(kind: str, key: str, identities: dict[str, str]) -> str:
    encoded = base64.b32encode(hashlib.sha256(key.encode()).digest()).decode().lower()[:16]
    identity = f"{kind}@{encoded}"
    if identity in identities and identities[identity] != key:
        raise ProjectContextError(f"scope ID collision: {identity}")
    identities[identity] = key
    return identity


def discover(cwd: str | Path, agents_home: str | Path = DEFAULT_AGENTS_HOME) -> dict:
    """Discover current source paths and metadata without creating or caching files."""
    errors: list[str] = []
    result: dict[str, Any] = {"context": {}, "skills": [], "fingerprint": None, "errors": errors}
    try:
        directory = _real(cwd)
        agents = _real(agents_home)
        if not directory.is_dir():
            raise ProjectContextError(f"cwd is not a directory: {directory}")
        active, canonical, common = _git_roots(directory)
        context = {"cwd": str(directory), "active_root": str(active), "canonical_root": str(canonical),
                   "git_common_dir": str(common) if common else None,
                   "instructions": []}
        result["context"] = context
        company = _ancestors(canonical)
        projects = _project_chain(active, directory) if common else [directory]
        instructions_seen: set[Path] = set()
        instruction_fingerprints: list[dict] = []
        for kind, owners in (("company", company), ("project", projects)):
            for owner in owners:
                if not owner.is_dir():
                    continue
                instruction = _instruction(owner, kind, instructions_seen, errors, instruction_fingerprints,
                                           active_root=active)
                if instruction:
                    context["instructions"].append(instruction)

        scopes: list[tuple[str, str, Path, str, list[Path] | None]] = []
        selected: set[Path] = set()
        manifest_path = agents / "skill-scopes.json"
        manifest_before = None
        if manifest_path.exists() or manifest_path.is_symlink():
            manifest_original = manifest_path.resolve(strict=True)
            manifest_before = _read_bytes(manifest_original)
            for kind, identity, names in load_skill_scopes(manifest_path):
                if kind == "cwd" and identity == str(directory) or kind == "git_common_dir" and common and identity == str(common):
                    packages = [agents / "optional-skills" / name for name in names]
                    selected.update(path.resolve() for path in packages)
                    scopes.append(("optional", kind + "\0" + identity, agents / "optional-skills", identity, packages))
            if _read_bytes(manifest_original) != manifest_before:
                raise ProjectContextError(f"manifest changed while reading: {manifest_path}")

        # Canonical company owners precede their project aliases. Exact originals
        # deduplicate to this owner; different packages with equal names survive.
        company_collections = {owner / ".agents/skills" for owner in company}
        owner_scopes = [("company", str(owner), owner, str(owner), None) for owner in company]
        owner_scopes.extend(scopes)
        for owner in projects:
            key = str(common) + "\0" + owner.relative_to(active).as_posix() if common else str(owner)
            owner_scopes.append(("repo" if common else "directory", key, owner, str(owner), None))
        identities: dict[str, str] = {}
        skill_ids: dict[str, Path] = {}
        originals: set[Path] = set()
        scope_fingerprints = []
        for kind, key, owner, label, explicit in owner_scopes:
            scope_id = _scope(kind, key, identities)
            collection = owner if explicit is not None else owner / ".agents/skills"
            if explicit is None and not collection.exists() and not collection.is_symlink():
                continue
            try:
                resolved_collection = collection.resolve(strict=True)
                if explicit is None:
                    if not resolved_collection.is_dir():
                        raise ProjectContextError(f"skill collection is not a directory: {collection}")
                    if resolved_collection != collection:
                        exact_company = resolved_collection in company_collections
                        if not exact_company and not (kind == "repo" and _inside(resolved_collection, active)):
                            raise ProjectContextError(f"skill collection symlink leaves applicable scope: {collection}")
                    candidates = sorted((path for path in collection.iterdir() if not _ignored(path.name)),
                                        key=lambda path: path.name)
                else:
                    candidates = explicit
                scope_fingerprints.append({"scope": scope_id, "collection": str(collection),
                                           "original": str(resolved_collection), "names": [path.name for path in candidates]})
                for package in candidates:
                    if not package.is_dir() and not package.is_symlink():
                        if package.name in {"README.md", "AGENTS.md", "AGENTS.override.md", ".gitkeep"}:
                            continue
                        raise ProjectContextError(f"unexpected non-package entry: {package}")
                    original = package.resolve(strict=True)
                    allowed = original in selected or any(_inside(original, path) for path in company_collections)
                    if kind in {"repo", "directory"} and _inside(original, active):
                        allowed = True
                        if common:
                            target_common = _git(original, "rev-parse", "--path-format=absolute", "--git-common-dir")
                            allowed = not target_common.returncode and _real(os.fsdecode(target_common.stdout).strip()) == common
                    if kind == "company" and _inside(original, collection):
                        allowed = True
                    if not allowed:
                        raise ProjectContextError(f"package symlink leaves applicable scope or repository: {package}")
                    if original in originals:
                        continue
                    validated = validate_package(package)
                    errors.extend(validated["errors"])
                    if validated["errors"]:
                        continue
                    originals.add(original)
                    record = {key: value for key, value in validated.items() if key != "errors"}
                    record.update(id=scope_id + "/" + record["name"], scope_kind=kind,
                                  scope_label=label, scope_id=scope_id)
                    if record["id"] in skill_ids and skill_ids[record["id"]] != original:
                        raise ProjectContextError(f"duplicate skill ID for different originals: {record['id']}")
                    skill_ids[record["id"]] = original
                    result["skills"].append(record)
            except (OSError, ValueError, RuntimeError) as error:
                errors.append(f"{collection}: {error}")
        result["skills"].sort(key=lambda record: record["id"])
        if manifest_before is not None and (manifest_path.resolve(strict=True) != manifest_original
                                            or _read_bytes(manifest_original) != manifest_before):
            raise ProjectContextError(f"manifest changed while reading: {manifest_path}")
        result["fingerprint"] = _json_hash({"context": context, "instructions": instruction_fingerprints,
                                             "scopes": scope_fingerprints, "skills": result["skills"],
                                             "manifest": hashlib.sha256(manifest_before).hexdigest() if manifest_before else None,
                                             "errors": errors})
    except (OSError, ValueError, RuntimeError, ConfigurationError) as error:
        errors.append(str(error))
    return result


def resolve_skill(cwd: str | Path, scoped_id: str,
                  agents_home: str | Path = DEFAULT_AGENTS_HOME) -> dict:
    """Resolve an exact current ID, returning its current stable-read source text."""
    discovery = discover(cwd, agents_home)
    if discovery["errors"]:
        raise ProjectContextError("\n".join(discovery["errors"]))
    records = [record for record in discovery["skills"] if record["id"] == scoped_id]
    if not records:
        raise ProjectContextError(f"unknown skill ID for current context: {scoped_id}")
    record = records[0]
    validated, text = _validate(record["path"])
    if validated["errors"]:
        raise ProjectContextError("\n".join(validated["errors"]))
    if validated["package_sha256"] != record["package_sha256"] or validated["original_root"] != record["original_root"]:
        raise ProjectContextError(f"package changed during resolution: {record['path']}")
    return {**record, "context": discovery["context"], "text": text}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ProjectContextError(message)


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    text_output = "--text" in arguments
    parser = _Parser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for command in ("context", "catalog", "resolve", "validate"):
        child = subparsers.add_parser(command)
        child.add_argument("--agents-home", default=str(DEFAULT_AGENTS_HOME))
        output = child.add_mutually_exclusive_group()
        output.add_argument("--json", action="store_true")
        if command == "resolve":
            output.add_argument("--text", action="store_true")
        if command == "validate":
            child.add_argument("--package", required=True)
        else:
            child.add_argument("--cwd", required=True)
        if command == "resolve":
            child.add_argument("--id", required=True)
    try:
        parsed = parser.parse_args(arguments)
    except ProjectContextError as error:
        if text_output:
            print(str(error), file=sys.stderr)
        else:
            print(json.dumps({"errors": [str(error)]}, ensure_ascii=False))
        return 2
    try:
        if parsed.command == "validate":
            result = validate_package(parsed.package)
        elif parsed.command == "resolve":
            result = resolve_skill(parsed.cwd, parsed.id, parsed.agents_home)
        else:
            result = discover(parsed.cwd, parsed.agents_home)
        if text_output:
            sys.stdout.write(result["text"])
        else:
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 1 if result.get("errors") else 0
    except (OSError, ValueError, RuntimeError) as error:
        if text_output:
            print(str(error), file=sys.stderr)
        else:
            print(json.dumps({"errors": [str(error)]}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
