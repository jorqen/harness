#!/usr/bin/env python3
"""Read exact inputs and materialize a disposable Git tree for one check.

Captured bytes exist only in this process. This module has no store, cache,
session persistence, or writes outside the caller's temporary destination.
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unicodedata
from pathlib import Path

from helpers.config import excluded_path as _excluded
from git_environment import GIT_STATE_VARIABLES, git_environment


VERSION = 2
GIT = "/usr/bin/git"


class StaleSnapshotError(RuntimeError):
    """Inputs no longer match the version for which evidence was collected."""


def _git_environment(overrides=None):
    return git_environment(overrides=overrides)


def _git(root, *args, input_data=None, environment=None):
    try:
        result = subprocess.run(
            [GIT, "-C", os.fspath(root), *args], input=input_data,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
            env=_git_environment(environment),
        )
    except OSError as error:
        raise RuntimeError("git is unavailable: %s" % error) from error
    if result.returncode:
        raise RuntimeError("git %s: %s" % (" ".join(args), result.stderr.decode("utf-8", "replace").strip()))
    return result.stdout


def _nul_names(data):
    if data and not data.endswith(b"\0"):
        raise RuntimeError("git returned an invalid NUL-delimited path list")
    return [os.fsdecode(item) for item in data[:-1].split(b"\0")] if data else []


def _safe_path(path):
    if not path or path.startswith("/") or "\0" in path:
        raise RuntimeError("unsafe repository path")
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise RuntimeError("unsafe repository path: %r" % path)
    return path


DEFAULT_OUTPUT_DIRS = frozenset((
    "__pycache__", "node_modules", "target", "dist", "build", ".venv", "venv",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".git", "state",
))
DEFAULT_OUTPUT_FILES = frozenset((".DS_Store", "coverage.xml", ".coverage"))


def _automatic_output(path):
    parts = path.split("/")
    name = parts[-1]
    return (any(part in DEFAULT_OUTPUT_DIRS for part in parts) or name in DEFAULT_OUTPUT_FILES or
            name.endswith((".pyc", ".pyo", ".class", ".o", ".so", ".dylib")))


def _normalise_exclude(exclude):
    result = []
    for item in exclude:
        item = os.fspath(item).replace("\\", "/").rstrip("/")
        _safe_path(item)
        result.append(item)
    return tuple(result)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _entry(kind, mode, data, target=None):
    result = {"kind": kind, "mode": mode, "digest": _digest(data)}
    if target is not None:
        result["target"] = target
    return result


def _from_bytes(mode, data):
    if mode == 0o160000:
        raise RuntimeError("submodules are not supported in isolated checks")
    if mode == 0o120000:
        target = os.fsdecode(data)
        return _entry("symlink", mode, data, target), data
    if mode not in (0o100644, 0o100755):
        raise RuntimeError("unsupported git entry mode %o" % mode)
    return _entry("file", mode, data), data


def _batch_blobs(root, object_ids):
    """Read Git blobs in one binary-safe cat-file invocation."""
    if not object_ids:
        return {}
    requested = sorted(set(object_ids))
    try:
        result = subprocess.run([GIT, "-C", os.fspath(root), "cat-file", "--batch"],
                                input=b"".join(item + b"\n" for item in requested),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
                                env=_git_environment())
    except OSError as error:
        raise RuntimeError("git is unavailable: %s" % error) from error
    if result.returncode:
        raise RuntimeError("git cat-file --batch: %s" % result.stderr.decode("utf-8", "replace").strip())
    blobs, offset = {}, 0
    for expected in requested:
        end = result.stdout.find(b"\n", offset)
        if end < 0:
            raise RuntimeError("git returned an incomplete batch header")
        header = result.stdout[offset:end].split(b" ")
        offset = end + 1
        if len(header) != 3 or header[0] != expected or header[1] != b"blob":
            raise RuntimeError("git returned an invalid batch blob")
        try:
            size = int(header[2])
        except ValueError as error:
            raise RuntimeError("git returned an invalid batch size") from error
        data_end = offset + size
        if data_end >= len(result.stdout) or result.stdout[data_end:data_end + 1] != b"\n":
            raise RuntimeError("git returned an incomplete batch blob")
        blobs[expected] = result.stdout[offset:data_end]
        offset = data_end + 1
    if offset != len(result.stdout):
        raise RuntimeError("git returned trailing batch data")
    return blobs


def _head(root):
    result = subprocess.run([GIT, "-C", os.fspath(root), "rev-parse", "--verify", "HEAD^{commit}"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
                            env=_git_environment())
    return result.stdout.decode("ascii").strip() if result.returncode == 0 else None


def _tree_entries(root, treeish):
    if treeish is None:
        return {}, {}
    data = _git(root, "ls-tree", "-rz", treeish)
    parsed = []
    for record in data[:-1].split(b"\0") if data else []:
        try:
            metadata, raw_path = record.split(b"\t", 1)
            raw_mode, object_type, object_id = metadata.split(b" ", 2)
        except ValueError as error:
            raise RuntimeError("git returned an invalid tree entry") from error
        if object_type != b"blob":
            raise RuntimeError("submodules are not supported in isolated checks")
        path = _safe_path(os.fsdecode(raw_path))
        parsed.append((path, int(raw_mode, 8), object_id))
    blobs = _batch_blobs(root, [object_id for _, _, object_id in parsed])
    entries, contents = {}, {}
    for path, mode, object_id in parsed:
        blob = blobs[object_id]
        entry, content = _from_bytes(mode, blob)
        entries[path], contents[path] = entry, content
    return entries, contents


def _index_entries(root):
    data = _git(root, "ls-files", "-s", "-z")
    parsed = []
    for record in data[:-1].split(b"\0") if data else []:
        try:
            metadata, raw_path = record.split(b"\t", 1)
            raw_mode, object_id, stage = metadata.split(b" ", 2)
        except ValueError as error:
            raise RuntimeError("git returned an invalid index entry") from error
        if stage != b"0":
            raise RuntimeError("unmerged index entries are not supported in review snapshots")
        if raw_mode == b"160000":
            raise RuntimeError("submodules are not supported in isolated checks")
        path = _safe_path(os.fsdecode(raw_path))
        parsed.append((path, int(raw_mode, 8), object_id))
    blobs = _batch_blobs(root, [object_id for _, _, object_id in parsed])
    entries, contents = {}, {}
    for path, mode, object_id in parsed:
        entry, content = _from_bytes(mode, blobs[object_id])
        entries[path], contents[path] = entry, content
    return entries, contents


def _stat_signature(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _stable_file(source, before):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(source, flags)
    except OSError as error:
        raise RuntimeError("cannot read snapshot input: %s" % source) from error
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or _stat_signature(opened) != _stat_signature(before):
            raise RuntimeError("unstable snapshot input: %s" % source)
        with os.fdopen(descriptor, "rb", closefd=False) as file:
            data = file.read()
    finally:
        os.close(descriptor)
    after = os.lstat(source)
    if _stat_signature(after) != _stat_signature(before):
        raise RuntimeError("unstable snapshot input: %s" % source)
    return data


def _stable_symlink(source, before):
    target = os.fsencode(os.readlink(source))
    after = os.lstat(source)
    if _stat_signature(after) != _stat_signature(before):
        raise RuntimeError("unstable snapshot input: %s" % source)
    return target


class _SymlinkAncestor(RuntimeError):
    pass


def _working_source(root, path):
    """Return a path and lstat without allowing an ancestor link to escape root."""
    current = root
    factual_parts = []
    parts = _safe_path(path).split("/")
    for index, component in enumerate(parts):
        # Git's index preserves its historical spelling.  On a case-insensitive
        # filesystem that spelling can differ from the live directory entry, so
        # use the latter as the public working-snapshot path.
        requested = current / component
        requested_info = os.lstat(requested)
        with os.scandir(current) as children:
            names = [child.name for child in children]
        factual = component if component in names else None
        if factual is None:
            normalized = unicodedata.normalize("NFC", component).casefold()
            matches = []
            for name in names:
                candidate = current / name
                candidate_info = os.lstat(candidate)
                if (unicodedata.normalize("NFC", name).casefold() == normalized and
                        (candidate_info.st_dev, candidate_info.st_ino) ==
                        (requested_info.st_dev, requested_info.st_ino)):
                    matches.append(name)
            if len(matches) == 1:
                factual = matches[0]
            else:
                factual = component
        current = current / factual
        factual_parts.append(factual)
        info = os.lstat(current)
        if index != len(parts) - 1 and stat.S_ISLNK(info.st_mode):
            raise _SymlinkAncestor("symlink ancestor in snapshot input: %s" % path)
    return current, info, "/".join(factual_parts)


def _working_entries(root, head_entries, exclude):
    indexed, _ = _index_entries(root)
    entries, contents = {}, {}
    for path in indexed:
        if _excluded(path, exclude):
            continue
        try:
            source, info, factual_path = _working_source(root, path)
        except FileNotFoundError:
            if path in head_entries:
                entries[path] = {"kind": "deleted", "mode": head_entries[path]["mode"], "digest": _digest(b"")}
            continue
        if stat.S_ISLNK(info.st_mode):
            raw_target = _stable_symlink(source, info)
            entries[factual_path] = _entry("symlink", 0o120000, raw_target, os.fsdecode(raw_target))
            contents[factual_path] = raw_target
        elif stat.S_ISREG(info.st_mode):
            data = _stable_file(source, info)
            mode = 0o100755 if info.st_mode & stat.S_IXUSR else 0o100644
            entries[factual_path] = _entry("file", mode, data)
            contents[factual_path] = data
        else:
            raise RuntimeError("unsupported working-tree entry: %s" % path)
    for path in _nul_names(_git(root, "ls-files", "--others", "--exclude-standard", "-z")):
        path = _safe_path(path)
        if _excluded(path, exclude) or _automatic_output(path):
            continue
        source, info, factual_path = _working_source(root, path)
        if stat.S_ISLNK(info.st_mode):
            raw_target = _stable_symlink(source, info)
            entries[factual_path] = _entry("symlink", 0o120000, raw_target, os.fsdecode(raw_target))
            contents[factual_path] = raw_target
        elif stat.S_ISREG(info.st_mode):
            data = _stable_file(source, info)
            mode = 0o100755 if info.st_mode & stat.S_IXUSR else 0o100644
            entries[factual_path] = _entry("file", mode, data)
            contents[factual_path] = data
        else:
            raise RuntimeError("unsupported untracked entry: %s" % path)
    return entries, contents


def _files_entries(root, exclude, workspace):
    """Read ordinary filesystem inputs without resolving symlinks or entering Git roots."""
    entries, contents, directories = {}, {}, {}
    def unreadable(error):
        raise RuntimeError('cannot enumerate snapshot inputs: %s' % error) from error
    for current, child_directories, files in os.walk(root, topdown=True, followlinks=False, onerror=unreadable):
        current_path = Path(current)
        if current_path != root:
            relative_current = current_path.relative_to(root).as_posix()
            current_info = os.lstat(current_path)
            directories[relative_current] = 0o40000 | stat.S_IMODE(current_info.st_mode)
        kept = []
        for directory in child_directories:
            relative = (current_path / directory).relative_to(root).as_posix()
            source = current_path / directory
            if stat.S_ISLNK(os.lstat(source).st_mode):
                if not _excluded(relative, exclude) and not _automatic_output(relative):
                    raw_target = _stable_symlink(source, os.lstat(source))
                    entries[relative] = _entry("symlink", 0o120000, raw_target, os.fsdecode(raw_target))
                    contents[relative] = raw_target
                continue
            nested_git = workspace and (current_path / directory / ".git").exists()
            if not _excluded(relative, exclude) and not _automatic_output(relative) and not nested_git:
                kept.append(directory)
        child_directories[:] = kept
        for name in files:
            source = current_path / name
            path = _safe_path(source.relative_to(root).as_posix())
            if _excluded(path, exclude) or _automatic_output(path):
                continue
            info = os.lstat(source)
            if stat.S_ISLNK(info.st_mode):
                raw_target = _stable_symlink(source, info)
                entries[path] = _entry("symlink", 0o120000, raw_target, os.fsdecode(raw_target))
                contents[path] = raw_target
            elif stat.S_ISREG(info.st_mode):
                data = _stable_file(source, info)
                mode = 0o100755 if info.st_mode & stat.S_IXUSR else 0o100644
                entries[path] = _entry("file", mode, data)
                contents[path] = data
            else:
                raise RuntimeError("unsupported filesystem entry: %s" % path)
    return entries, contents, directories


def _without_excluded(entries, contents, exclude):
    if not exclude:
        return entries, contents
    selected = {path: entry for path, entry in entries.items() if not _excluded(path, exclude)}
    return selected, {path: data for path, data in contents.items() if path in selected}


def _snapshot_digest(snapshot):
    keys = ("version", "mode", "kind", "entries", "directories")
    public = {key: snapshot[key] for key in keys}
    encoded = json.dumps(public, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    return _digest(encoded)


def _entries_digest(entries):
    return _digest(json.dumps(entries, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii"))


def snapshot_digest(snapshot):
    """Return the stable identity of selected entries after caller-side filtering."""
    return _snapshot_digest(snapshot)


def capture(root: Path, mode="working", kind="git", exclude=(), revision=None):
    """Capture ``working``, ``staged`` or ``head`` without parsing Git text paths."""
    root = Path(root).resolve()
    if kind not in ("git", "files", "workspace"):
        raise ValueError("unsupported snapshot kind: %s" % kind)
    if mode not in ("working", "staged", "head"):
        raise ValueError("unsupported snapshot mode: %s" % mode)
    if revision is not None and (kind != 'git' or mode != 'head'):
        raise ValueError('an explicit revision requires a Git head snapshot')
    exclude = _normalise_exclude(exclude)
    if kind == "git":
        if _git(root, "rev-parse", "--is-inside-work-tree").strip() != b"true":
            raise ValueError("snapshot root is not a Git work tree")
        head = (_git(root, 'rev-parse', '--verify', revision + '^{commit}').decode('ascii').strip()
                if revision is not None else _head(root))
        head_entries, head_contents = _tree_entries(root, head)
        head_entries, head_contents = _without_excluded(head_entries, head_contents, exclude)
        if mode == "head":
            entries, contents = _tree_entries(root, head)
        elif mode == "staged":
            entries, contents = _index_entries(root)
        else:
            entries, contents = _working_entries(root, head_entries, exclude)
    else:
        if mode != "working":
            raise ValueError("%s snapshots support working mode only" % kind)
        head = None
        head_entries, head_contents = {}, {}
        entries, contents, directories = _files_entries(root, exclude, workspace=(kind == "workspace"))
    if kind == "git":
        directories = {}
    entries, contents = _without_excluded(entries, contents, exclude)
    captured_contents = {_digest(data): data for data in [*head_contents.values(), *contents.values()]}
    snapshot = {"version": VERSION, "root": str(root), "mode": mode, "kind": kind,
                "head": head, "digest": "", "entries": entries,
                "_contents": captured_contents, "exclude": list(exclude),
                "head_entries": head_entries, "head_digest": _entries_digest(head_entries),
                "directories": directories}
    if revision is not None:
        snapshot['revision'] = head
    snapshot["digest"] = _snapshot_digest(snapshot)
    return snapshot


def _destination_path(destination, relative, allow_leaf_symlink=False):
    destination = destination.resolve()
    path = destination
    parts = _safe_path(relative).split("/")
    for index, component in enumerate(parts):
        path = path / component
        if os.path.lexists(path) and os.path.islink(path) and (index != len(parts) - 1 or not allow_leaf_symlink):
            raise ValueError("materialization path traverses a symlink: %s" % relative)
    if path.parent != destination:
        path.parent.mkdir(parents=True, exist_ok=True)
        if os.path.islink(path.parent) or not path.parent.is_dir():
            raise ValueError("materialization path has an unsafe parent: %s" % relative)
    return path


def _read_entry_content(snapshot, path, entry):
    try:
        data = snapshot['_contents'][entry['digest']]
    except (KeyError, TypeError) as error:
        raise ValueError("captured content is unavailable: %s" % path) from error
    if _digest(data) != entry["digest"]:
        raise ValueError("corrupt snapshot content: %s" % path)
    return data


def _write_entry(snapshot, destination, path, entry, replace=False):
    target = _destination_path(destination, path, allow_leaf_symlink=replace)
    if replace and os.path.lexists(target):
        os.unlink(target)
    data = _read_entry_content(snapshot, path, entry)
    if entry["kind"] == "symlink":
        os.symlink(os.fsdecode(data), target)
    elif entry["kind"] == "file":
        with open(target, "xb") as file:
            file.write(data)
        os.chmod(target, entry["mode"] & 0o777)
    else:
        raise ValueError("unsupported snapshot entry kind")


def _remove_unselected(destination, source_entries, selected_entries):
    for path in sorted(source_entries):
        selected = selected_entries.get(path)
        if selected is None or selected["kind"] == "deleted":
            removed = _destination_path(destination, path, allow_leaf_symlink=True)
            os.unlink(removed)
            parent = removed.parent
            while parent != destination:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent


def _apply_selected(snapshot, destination, source_entries):
    for path in sorted(snapshot["entries"]):
        entry = snapshot["entries"][path]
        if entry["kind"] != "deleted":
            _write_entry(snapshot, destination, path, entry, replace=path in source_entries)


def _create_directories(destination, directories):
    for path in sorted(directories, key=lambda value: (value.count("/"), value)):
        target = _destination_path(destination, path)
        if os.path.lexists(target):
            if os.path.islink(target) or not target.is_dir():
                raise ValueError("materialization directory conflicts with entry: %s" % path)
        else:
            target.mkdir()
        os.chmod(target, directories[path] & 0o777)


def _tree_from_entries(snapshot, repository, entries, label):
    """Create an object tree with an isolated index and disposable worktree."""
    temporary_worktree = Path(tempfile.mkdtemp(prefix="snapshot-" + label + "-", dir=repository.parent))
    index_descriptor, index_name = tempfile.mkstemp(prefix="snapshot-" + label + "-", dir=repository / ".git")
    os.close(index_descriptor)
    os.unlink(index_name)
    environment = {"GIT_DIR": str(repository / ".git"), "GIT_WORK_TREE": str(temporary_worktree),
                   "GIT_INDEX_FILE": index_name}
    try:
        for path in sorted(entries):
            entry = entries[path]
            if entry["kind"] != "deleted":
                _write_entry(snapshot, temporary_worktree, path, entry)
        _git(repository, "add", "-A", "-f", environment=environment)
        return _git(repository, "write-tree", environment=environment).strip().decode("ascii")
    finally:
        shutil.rmtree(temporary_worktree, ignore_errors=True)
        try:
            os.unlink(index_name)
        except FileNotFoundError:
            pass


def materialize(snapshot, destination: Path):
    """Write a detached copy with Git views matching the captured mode.

    It returns identities for verifying the temporary tree, while all source Git state is
    kept outside this repository and all content comes from this invocation's captured bytes.
    """
    if snapshot.get("version") != VERSION or snapshot.get("kind") not in ("git", "files", "workspace"):
        raise ValueError("unsupported snapshot format")
    if snapshot.get("digest") != snapshot_digest(snapshot):
        raise ValueError("snapshot digest does not match its entries")
    if snapshot.get("kind") == "git" and snapshot.get("head_digest") != _entries_digest(snapshot.get("head_entries", {})):
        raise ValueError("snapshot head digest does not match its entries")
    destination = Path(destination)
    if destination.is_symlink():
        raise ValueError("materialization destination must not be a symlink")
    destination = destination.resolve()
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("materialization destination must be empty")
    destination.mkdir(parents=True, exist_ok=True)
    if snapshot["kind"] != "git":
        _create_directories(destination, snapshot.get("directories", {}))
        _apply_selected(snapshot, destination, {})
        return {"source_head_tree": None, "selected_tree": None,
                "expected_head_tree": None, "expected_index_tree": None}

    source_entries = snapshot.get("head_entries")
    if not isinstance(source_entries, dict):
        raise ValueError("Git snapshot has no source head tree")
    for path in sorted(source_entries):
        _write_entry(snapshot, destination, path, source_entries[path])
    _git(destination, "init", "-q")
    _git(destination, "add", "-A", "-f")
    source_tree = _git(destination, "write-tree").strip().decode("ascii")
    source_commit = _git(destination, "-c", "user.name=snapshot", "-c", "user.email=snapshot@local",
                         "commit-tree", source_tree, "-m", "snapshot source").strip().decode("ascii")
    _git(destination, "update-ref", "HEAD", source_commit)

    selected_tree = _tree_from_entries(snapshot, destination, snapshot["entries"], "selected")
    _remove_unselected(destination, source_entries, snapshot["entries"])
    _apply_selected(snapshot, destination, source_entries)

    if snapshot['mode'] == 'working':
        # Keep selected new/ignored tracked inputs discoverable by ls-files and
        # default diff while their content remains a working-tree input.
        new_paths = [path for path, entry in snapshot['entries'].items()
                     if path not in source_entries and entry['kind'] != 'deleted']
        if new_paths:
            _git(destination, 'add', '-N', '-f', '--pathspec-from-file=-', '--pathspec-file-nul',
                 input_data=b''.join(os.fsencode(path) + b'\0' for path in new_paths))
    elif snapshot["mode"] == "staged":
        _git(destination, "add", "-A", "-f")
    elif snapshot["mode"] == "head":
        _git(destination, "add", "-A", "-f")
        selected_commit = _git(destination, "-c", "user.name=snapshot", "-c", "user.email=snapshot@local",
                               "commit-tree", selected_tree, "-p", source_commit,
                               "-m", "snapshot selected").strip().decode("ascii")
        _git(destination, "update-ref", "HEAD", selected_commit)
        _git(destination, "reset", "--mixed", "HEAD")
    if snapshot["mode"] == "working":
        expected_head_tree = source_tree
        expected_index_tree = _git(destination, 'write-tree').strip().decode('ascii')
    elif snapshot["mode"] == "staged":
        expected_head_tree = source_tree
        expected_index_tree = selected_tree
    else:
        expected_head_tree = selected_tree
        expected_index_tree = selected_tree
    return {"source_head_tree": source_tree, "selected_tree": selected_tree,
            "expected_head_tree": expected_head_tree, "expected_index_tree": expected_index_tree, 'expected_head': _head(destination)}

def assert_unchanged(snapshot):
    """Return whether recapturing the same public scope yields the same digest."""
    try:
        exclude = snapshot.get("exclude")
        if exclude is None:
            exclude = ()
        current = capture(Path(snapshot["root"]), mode=snapshot["mode"], kind=snapshot["kind"],
                          exclude=exclude, revision=snapshot.get('revision'))
    except (KeyError, OSError, RuntimeError, ValueError):
        return False
    return current["digest"] == snapshot.get("digest") and current.get('head') == snapshot.get('head')


def verify_materialized(snapshot, destination: Path, materialization=None):
    """Verify all selected inputs and no new non-output input in a copy."""
    try:
        copied = capture(destination, kind="git" if snapshot["kind"] == "git" else snapshot["kind"],
                          exclude=snapshot.get("exclude", ()))
    except (KeyError, OSError, RuntimeError, ValueError):
        return False
    expected = {path: entry for path, entry in snapshot.get("entries", {}).items() if entry['kind'] != 'deleted'}
    actual = {path: entry for path, entry in copied['entries'].items() if entry['kind'] != 'deleted'}
    if actual != expected or copied.get("directories", {}) != snapshot.get("directories", {}):
        return False
    if materialization is None or snapshot.get("kind") != "git":
        return True
    try:
        destination = Path(destination)
        head_tree = _git(destination, "rev-parse", "HEAD^{tree}").strip().decode("ascii")
        index_tree = _git(destination, "write-tree").strip().decode("ascii")
    except (RuntimeError, OSError):
        return False
    return (head_tree == materialization.get("expected_head_tree") and
            index_tree == materialization.get("expected_index_tree") and _head(destination) == materialization.get('expected_head'))


def symlink_targets(snapshot):
    """Return captured link text for runner policy without dereferencing it."""
    return {path: entry["target"] for path, entry in snapshot.get("entries", {}).items()
            if entry.get("kind") == "symlink"}
