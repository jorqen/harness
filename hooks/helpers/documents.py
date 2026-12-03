"""Small, safe validator for local document references.

This deliberately recognises only the link forms used by the shared
configuration documents.  It is not a general Markdown parser.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
from typing import Callable, Collection, Mapping, Optional, Union
from urllib.parse import unquote, urlsplit
import unicodedata


PathLike = Union[str, Path]


@dataclass(frozen=True)
class DocumentReference:
    """A recognised local or external document reference."""

    path: str
    line: int
    target: str
    kind: str


@dataclass(frozen=True)
class DocumentFinding:
    """A failed local reference check."""

    path: str
    line: int
    target: str
    message: str


@dataclass(frozen=True)
class DocumentInspection:
    """References found in one document and local-reference failures."""

    references: list[DocumentReference]
    findings: list[DocumentFinding]


_ATX_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]+|$)(.*)$")
_SETEXT_UNDERLINE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_INLINE_LINK = re.compile(r"(?<![!\\])\[[^]\n]*\]\(\s*(<[^>\n]+>|(?:\\.|[^\s)])+)(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
_REFERENCE_DEFINITION = re.compile(r"^ {0,3}\[([^]\n]+)\]:\s*(<[^>\n]+>|\S+)(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*$")
_REFERENCE_USE = re.compile(r"(?<![!\\])\[([^]\n]+)\](?:\[([^]\n]*)\])?")
_IMPORT_LINE = re.compile(r"^\s*@(<[^>\n]+>|\S+)\s*$")
_HTML_ANCHOR = re.compile(r"\b(?:id|name)\s*=\s*(?:\"([^\"]+)\"|'([^']+)'|([^\s>`]+))", re.IGNORECASE)
_INLINE_CODE = re.compile(r"(`+)(?:(?!\1)[^\n])*\1")
_EXTERNAL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_EXTERNAL_AUTHORITY = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_TERMINAL_LINE = re.compile(r":[1-9][0-9]*$")
_IMPORT_DOCUMENTS = frozenset(("CLAUDE.md", "CLAUDE.local.md"))


def _without_inline_code(line: str) -> str:
    return _INLINE_CODE.sub(lambda match: " " * len(match.group(0)), line)


def _is_fence_start(line: str) -> tuple[str, int] | None:
    match = _FENCE.match(line)
    if match is None:
        return None
    marker = match.group(1)
    return marker[0], len(marker)


def _unfenced_lines(text: str) -> list[tuple[int, str]]:
    """Yield source lines outside fenced code blocks."""
    result: list[tuple[int, str]] = []
    fence: tuple[str, int] | None = None
    for line_number, original in enumerate(text.splitlines(), 1):
        start = _is_fence_start(original)
        if fence is not None:
            if start is not None and start[0] == fence[0] and start[1] >= fence[1]:
                fence = None
            continue
        if start is not None:
            fence = start
            continue
        result.append((line_number, original))
    return result


def _content_lines(text: str) -> list[tuple[int, str]]:
    """Yield non-fenced lines with inline code spans made inert."""
    return [(line_number, _without_inline_code(line)) for line_number, line in _unfenced_lines(text)]


def _normalise_label(label: str) -> str:
    return " ".join(label.split()).casefold()


def _slug(heading: str) -> str:
    cleaned = re.sub(r"<[^>]*>", "", heading).casefold()
    allowed = []
    for character in cleaned:
        category = unicodedata.category(character)
        if character in {"-", "_", " "} or category[0] in {"L", "N", "M"}:
            allowed.append(character)
    return "".join(allowed).replace(" ", "-")


def document_anchors(text: str) -> set[str]:
    """Return GitHub-like heading anchors plus explicit HTML ids and names."""
    anchors: set[str] = set()
    occurrences: dict[str, int] = {}
    lines = _unfenced_lines(text)
    for index, (_, line) in enumerate(lines):
        for match in _HTML_ANCHOR.finditer(_without_inline_code(line)):
            anchors.add(next(value for value in match.groups() if value is not None))
        heading = _ATX_HEADING.match(line)
        title: str | None = None
        if heading is not None:
            title = re.sub(r"[ \t]+#+[ \t]*$", "", heading.group(1)).strip()
        elif index and _SETEXT_UNDERLINE.match(line) and lines[index - 1][1].strip():
            title = lines[index - 1][1].strip()
        if title is None:
            continue
        slug = _slug(title)
        suffix = occurrences.get(slug, 0)
        occurrences[slug] = suffix + 1
        anchors.add(slug if suffix == 0 else "%s-%d" % (slug, suffix))
    return anchors


def _logical_roots(roots: Optional[Mapping[PathLike, PathLike]]) -> list[tuple[Path, Path]]:
    if roots is None:
        return []
    mappings = {}
    for logical, physical in roots.items():
        source, target = _normalise_path(Path(logical)), _normalise_path(Path(physical))
        mappings[source] = target
        mappings[source.resolve(strict=False)] = target
    return sorted(mappings.items(), key=lambda item: len(item[0].parts), reverse=True)


def _physical_path(logical: Path, roots: list[tuple[Path, Path]]) -> Path:
    # A destination can live beneath its source (the runner's state directory).
    # Treat that more-specific boundary as physical, instead of mapping it again.
    physical_roots = {root for _, physical in roots for root in (physical, physical.resolve(strict=False))}
    for logical_root, physical_root in roots:
        try:
            relative = logical.relative_to(logical_root)
        except ValueError:
            continue
        if any(len(root.parts) >= len(logical_root.parts) and logical.is_relative_to(root)
               for root in physical_roots):
            return logical
        return physical_root / relative
    return logical


def map_document_path(path: PathLike, logical_roots: Optional[Mapping[PathLike, PathLike]] = None) -> Path:
    """Map the closest logical root once, preserving already physical paths."""
    return _physical_path(_normalise_path(Path(path)), _logical_roots(logical_roots))


def _normalise_path(path: Path) -> Path:
    return Path(os.path.abspath(os.path.normpath(os.fspath(path))))


def _allowed_target(path: Path, roots: Optional[Collection[PathLike]],
                    files: Optional[Collection[PathLike]]) -> bool:
    if roots is None and files is None:
        return True
    resolved = path.resolve(strict=False)
    for root in roots or ():
        try:
            resolved.relative_to(_normalise_path(Path(root)).resolve(strict=False))
            return True
        except ValueError:
            pass
    return any(resolved == _normalise_path(Path(file)).resolve(strict=False) for file in files or ())


class DocumentResolutionError(ValueError):
    """A local document path cannot be followed within the declared boundary."""


def _shared_document_target(path: Path, roots: list[tuple[Path, Path]],
                            shared_paths: Optional[Collection[PathLike]]) -> Path | None:
    """Recognize only the exact dependency links produced by gate.link_dependencies."""
    for value in sorted(shared_paths or (), key=lambda item: len(Path(item).parts), reverse=True):
        source = _normalise_path(Path(value))
        materialized = _physical_path(source, roots)
        if materialized == source:
            continue
        prefixes = {source, materialized,
                    source.parent.resolve(strict=False) / source.name,
                    materialized.parent.resolve(strict=False) / materialized.name}
        try:
            prefixes.add(source.resolve(strict=False))
        except RuntimeError:
            # An unrelated broken declaration cannot authorize this path.
            pass
        relative = None
        for prefix in prefixes:
            try:
                relative = path.relative_to(prefix)
                break
            except ValueError:
                pass
        if relative is None:
            continue
        try:
            expected = source.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise DocumentResolutionError("shared dependency is unavailable: %s" % source) from error
        if (not materialized.is_symlink() or os.readlink(materialized) != os.fspath(expected)
                or materialized.resolve(strict=False) != expected):
            raise DocumentResolutionError("shared dependency has an invalid materialized link: %s" % materialized)
        if relative.parts and not expected.is_dir():
            raise DocumentResolutionError("shared dependency is not a directory: %s" % source)
        return expected / relative
    return None


def resolve_document_path(path: PathLike, *, logical_roots: Optional[Mapping[PathLike, PathLike]] = None,
                          allowed_roots: Optional[Collection[PathLike]] = None,
                          allowed_files: Optional[Collection[PathLike]] = None,
                          shared_paths: Optional[Collection[PathLike]] = None,
                          target_filter: Optional[Callable[[Path], bool]] = None) -> Path:
    """Resolve file aliases, remapping every hop before reading target content.

    Absolute aliases inside a materialized tree can still name its live logical
    root. Mapping only the initial path would silently follow them back to live.
    ``shared_paths`` contains explicitly declared logical dependency paths; only
    their verified materialized links may retain the live dependency source.
    """
    roots = _logical_roots(logical_roots)
    current = _normalise_path(Path(path))
    seen: set[Path] = set()
    linked = False
    while True:
        if target_filter is not None and not target_filter(current):
            raise DocumentResolutionError("target is outside configuration coverage")
        shared = _shared_document_target(current, roots, shared_paths)
        physical = shared if shared is not None else _normalise_path(_physical_path(current, roots))
        if physical in seen:
            raise DocumentResolutionError("local target has a symbolic link cycle")
        seen.add(physical)
        if target_filter is not None and not target_filter(physical):
            raise DocumentResolutionError("target is outside configuration coverage")
        try:
            # Preserve explicit directory adapters, while remapping an adapter
            # that points back into a logical root to the corresponding snapshot.
            canonical_parent = physical.parent.resolve(strict=False) / physical.name
        except RuntimeError as error:
            raise DocumentResolutionError("local target has a symbolic link cycle") from error
        remapped = canonical_parent if shared is not None else _normalise_path(_physical_path(canonical_parent, roots))
        if remapped != canonical_parent:
            current = remapped
            continue
        physical = canonical_parent
        if target_filter is not None and not target_filter(physical):
            raise DocumentResolutionError("target is outside configuration coverage")
        if not physical.is_symlink():
            if not _allowed_target(physical, allowed_roots, allowed_files):
                raise DocumentResolutionError("outside allowed roots")
            if linked and not physical.exists():
                raise DocumentResolutionError("local target is a broken symbolic link")
            return physical
        linked = True
        target = Path(os.readlink(physical))
        current = _normalise_path(target if target.is_absolute() else physical.parent / target)


def _broken_symlink(path: Path) -> bool:
    current = path
    while True:
        if current.is_symlink() and not current.exists():
            return True
        if current.parent == current:
            return False
        current = current.parent


def reference_target(target: str) -> tuple[str, str] | None:
    """Return a decoded local path and fragment, or ``None`` for an external URL.

    A terminal ``:positive-line`` is editor location syntax, not part of a local
    path.  The line itself is intentionally not validated.
    """
    value = target[1:-1] if target.startswith("<") and target.endswith(">") else target
    scheme = _EXTERNAL_SCHEME.match(value)
    if (not value or value.startswith("//") or _EXTERNAL_AUTHORITY.match(value)
            or scheme is not None and '.' not in scheme.group(0)):
        return None
    raw_path, separator, raw_fragment = value.partition('#')
    line = _TERMINAL_LINE.search(raw_path)
    local_prefix = raw_path[:line.start()] if line is not None else ''
    if line is not None and (os.path.isabs(local_prefix) or local_prefix.startswith('~/')
                             or '/' in local_prefix or Path(local_prefix).suffix):
        return unquote(local_prefix).replace(r"\(", "(").replace(r"\)", ")"), unquote(raw_fragment) if separator else ''
    if scheme is not None:
        return None
    parsed = urlsplit(value)
    path = unquote(parsed.path).replace(r"\(", "(").replace(r"\)", ")")
    terminal_line = _TERMINAL_LINE.search(path)
    return (path[:terminal_line.start()] if terminal_line is not None else path), unquote(parsed.fragment)


def _references(text: str, display_path: str) -> list[DocumentReference]:
    lines = _content_lines(text)
    import_documents = Path(display_path).name in _IMPORT_DOCUMENTS
    definitions: dict[str, str] = {}
    for _, line in lines:
        definition = _REFERENCE_DEFINITION.match(line)
        if definition is not None:
            definitions[_normalise_label(definition.group(1))] = definition.group(2)
    found: list[DocumentReference] = []
    for line_number, line in lines:
        definition = _REFERENCE_DEFINITION.match(line)
        if definition is not None:
            continue
        for match in _INLINE_LINK.finditer(line):
            found.append(DocumentReference(display_path, line_number, match.group(1), "markdown-link"))
        import_match = _IMPORT_LINE.match(line) if import_documents else None
        if import_match is not None:
            found.append(DocumentReference(display_path, line_number, import_match.group(1), "import"))
        for match in _REFERENCE_USE.finditer(line):
            if "(" in line[match.end():match.end() + 1]:
                continue
            label = match.group(2) if match.group(2) else match.group(1)
            target = definitions.get(_normalise_label(label))
            if target is not None:
                found.append(DocumentReference(display_path, line_number, target, "reference-link"))
    return found


def document_references(text: str, logical_path: PathLike) -> list[DocumentReference]:
    """Return supported references from text without inspecting any targets."""
    return _references(text, os.fspath(logical_path))


def inspect_document(document: PathLike, *, logical_path: PathLike | None = None,
                     logical_roots: Optional[Mapping[PathLike, PathLike]] = None,
                     allowed_roots: Optional[Collection[PathLike]] = None,
                     allowed_files: Optional[Collection[PathLike]] = None,
                     shared_paths: Optional[Collection[PathLike]] = None,
                     target_filter: Optional[Callable[[Path], bool]] = None) -> DocumentInspection:
    """Inspect supported local Markdown links without reading or executing targets.

    ``logical_path`` names a document in its original tree.  With
    ``logical_roots``, its local and absolute links are resolved in a materialized
    snapshot instead of silently returning to the original filesystem tree.
    ``allowed_roots`` and ``allowed_files`` optionally restrict which physical
    targets may be inspected; targets outside them are reported without reading
    their contents.  ``target_filter`` is also applied to both the logical and
    resolved physical target before any target content is read.
    """
    source = Path(document)
    display_path = os.fspath(logical_path if logical_path is not None else source)
    logical_source = Path(logical_path) if logical_path is not None else source
    roots = _logical_roots(logical_roots)
    try:
        source = resolve_document_path(source, logical_roots=logical_roots, shared_paths=shared_paths,
                                       target_filter=target_filter)
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeError, DocumentResolutionError) as error:
        return DocumentInspection([], [DocumentFinding(display_path, 0, "", "unable to read document: %s" % error)])
    references = document_references(text, display_path)
    findings: list[DocumentFinding] = []
    anchors_cache: dict[Path, set[str]] = {}
    for reference in references:
        parts = reference_target(reference.target)
        if parts is None:
            continue
        local_target, fragment = parts
        if not local_target:
            logical_target = logical_source
        elif local_target == "~" or local_target.startswith("~/"):
            logical_target = Path(local_target).expanduser()
        else:
            logical_target = Path(local_target) if os.path.isabs(local_target) else logical_source.parent / local_target
        logical_target = _normalise_path(logical_target)
        try:
            physical_target = resolve_document_path(logical_target, logical_roots=logical_roots,
                                                    allowed_roots=allowed_roots, allowed_files=allowed_files,
                                                    shared_paths=shared_paths,
                                                    target_filter=target_filter)
        except DocumentResolutionError as error:
            findings.append(DocumentFinding(display_path, reference.line, reference.target, str(error)))
            continue
        if not physical_target.exists() and _broken_symlink(_physical_path(logical_target, roots)):
            findings.append(DocumentFinding(display_path, reference.line, reference.target,
                                             "local target is a broken symbolic link"))
            continue
        if not physical_target.exists():
            findings.append(DocumentFinding(display_path, reference.line, reference.target,
                                             "local target does not exist"))
            continue
        if fragment:
            try:
                anchors = anchors_cache.get(physical_target)
                if anchors is None:
                    anchors = document_anchors(physical_target.read_text(encoding="utf-8"))
                    anchors_cache[physical_target] = anchors
            except (OSError, UnicodeError) as error:
                findings.append(DocumentFinding(display_path, reference.line, reference.target,
                                                 "unable to read local target: %s" % error))
                continue
            if fragment not in anchors:
                findings.append(DocumentFinding(display_path, reference.line, reference.target,
                                                 "local anchor does not exist"))
    return DocumentInspection(references, findings)
