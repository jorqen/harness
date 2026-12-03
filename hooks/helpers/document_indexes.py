"""Explicit recursive documentation indexes, using the shared Markdown link grammar."""
from dataclasses import dataclass
import os
from pathlib import Path

from .documents import (DocumentResolutionError, _content_lines, document_references,
                        reference_target, resolve_document_path)


INDEX_NAMES = frozenset({'AGENTS.md', 'README.md'})
MARKER = '<!-- docs-index: recursive -->'


@dataclass
class DocumentIndex:
    documents: dict[Path, Path]
    aliases: dict[Path, Path]


def absolute(path):
    return Path(os.path.abspath(os.path.expanduser(os.fspath(path))))


def _shared_locations(inventory):
    physical = [inventory.physical(path) for path in inventory.shared_paths]
    return {root for path in physical for root in (path, path.parent.resolve() / path.name)}


def _document_tree(root, inventory, skip_dirs, target_filter):
    """Walk source documentation without crossing repository or dependency boundaries."""
    base = inventory.physical(root)
    shared = _shared_locations(inventory)

    def walk_error(error):
        inventory.error(root, 'cannot enumerate document index: ' + type(error).__name__)

    for current, directories, files in os.walk(base, followlinks=False, onerror=walk_error):
        physical = Path(current)
        logical = root / physical.relative_to(base)
        directories[:] = [name for name in directories if name not in skip_dirs
                          and physical / name not in shared
                          and not (physical / name).is_symlink()
                          and not (physical / name / '.git').exists()
                          and not (physical / name / '.git').is_symlink()
                          and target_filter(logical / name) and target_filter(physical / name)]
        yield logical, physical, [name for name in files if physical / name not in shared]


def discover_indexes(root, inventory, *, skip_dirs, target_filter):
    """Discover only opt-in indexes for a workspace validator."""
    for logical, _, files in _document_tree(root, inventory, skip_dirs, target_filter):
        for name in sorted(INDEX_NAMES.intersection(files)):
            discover_index(logical / name, inventory, skip_dirs=skip_dirs, target_filter=target_filter)


def canonical_document(path, index, inventory, skip_dirs, target_filter):
    """Restrict the shared resolver to active files in this index's own tree."""
    base = inventory.physical(index.parent)
    shared = _shared_locations(inventory)

    def active(candidate):
        physical = inventory.physical(candidate)
        if not target_filter(candidate) or not target_filter(physical):
            return False
        if any(physical.is_relative_to(root) for root in shared):
            return False
        for root in {base, base.resolve()}:
            try:
                relative = physical.relative_to(root)
            except ValueError:
                continue
            return (not any(part in skip_dirs for part in relative.parts[:-1])
                    and not any((root / Path(*relative.parts[:length])).is_symlink()
                                for length in range(1, len(relative.parts))))
        return False

    try:
        resolved = resolve_document_path(path, logical_roots=inventory.mappings,
                                         shared_paths=inventory.shared_paths,
                                         allowed_roots=inventory.allowed or None, target_filter=active)
    except DocumentResolutionError:
        return None
    return resolved if resolved.is_relative_to(base.resolve()) and resolved.is_file() else None


def discover_index(index, inventory, *, skip_dirs, target_filter):
    """Fingerprint index opt-in and, when enabled, its active document tree."""
    physical = inventory.physical(index)
    if not target_filter(index) or not target_filter(physical):
        return
    # An index alias does not create a second owner for its canonical index.
    if physical.is_symlink() or any(physical.is_relative_to(root) for root in _shared_locations(inventory)):
        return
    inventory.add(index)
    if inventory.inputs.get(str(index)) == ['excluded']:
        return
    try:
        text = physical.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return
    if not any(line.strip() == MARKER for _, line in _content_lines(text)):
        return
    inventory.add(index, document=True)
    documents = {}
    aliases = {}
    base = inventory.physical(index.parent)

    for logical, current, files in _document_tree(index.parent, inventory, skip_dirs, target_filter):
        inventory.add(logical)
        for name in files:
            if Path(name).suffix.lower() != '.md':
                continue
            source = logical / name
            physical_source = Path(current) / name
            if physical_source.is_symlink():
                # External aliases require no duplicate entry and their contents
                # must not be read just to prove coverage of this index.
                inventory.inputs.setdefault(str(source), ['document-alias', physical_source.lstat().st_mode,
                                                           os.readlink(physical_source)])
            canonical = canonical_document(source, index, inventory, skip_dirs, target_filter)
            if canonical is None:
                continue
            canonical_logical = index.parent / canonical.relative_to(base.resolve())
            inventory.add(canonical_logical)
            documents[canonical] = canonical_logical
            aliases[source] = canonical
            aliases[canonical_logical] = canonical
    inventory.document_indexes[index] = DocumentIndex(documents, aliases)


def inspect_indexes(inventory):
    """Require in-tree Markdown paths from each opt-in index to every document."""
    for index, graph in inventory.document_indexes.items():
        pending = [graph.aliases[index]]
        visited = set()
        while pending:
            physical = pending.pop()
            if physical in visited:
                continue
            visited.add(physical)
            document = graph.documents[physical]
            try:
                text = physical.read_text(encoding='utf-8')
            except (OSError, UnicodeError):
                inventory.error(document, 'document cannot be read as UTF-8')
                continue
            for reference in document_references(text, document):
                if reference.kind not in {'markdown-link', 'reference-link'}:
                    continue
                parts = reference_target(reference.target)
                if parts is None:
                    continue
                name = parts[0]
                target = absolute(Path(name).expanduser() if name.startswith(('~/', '/'))
                                  else document.parent / name) if name else document
                canonical = graph.aliases.get(target)
                if canonical is not None and canonical not in visited:
                    pending.append(canonical)
        for physical in sorted(graph.documents.keys() - visited):
            inventory.error(graph.documents[physical], 'document is unreachable from recursive index: ' + str(index))
