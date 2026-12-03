"""Static command discovery and executable fingerprints for gate configuration."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
from pathlib import Path

from . import config


ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SEPARATORS = {";", "&&", "||", "|", "&", "(", ")"}
REDIRECTIONS = {">", ">>", "<", "<<", "<>", ">&", "<&"}
RESERVED = {"!", "{", "}", "if", "then", "elif", "else", "fi", "while", "until", "do", "done", "case", "esac", "in", "function"}
BUILTINS = {".", ":", "alias", "bg", "break", "cd", "command", "continue", "echo", "eval", "exec", "exit",
            "export", "false", "getopts", "jobs", "local", "printf", "pwd", "read", "readonly", "return", "set",
            "shift", "test", "times", "trap", "true", "type", "ulimit", "umask", "unalias", "unset", "wait", "["}


def command_words(command: str) -> list[str]:
    """Return only unquoted shell command positions; never execute the command."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars="|&;()<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    words, expecting, for_header, redirect_target = [], True, False, False
    for token in lexer:
        if redirect_target:
            redirect_target = False
            continue
        if token in REDIRECTIONS:
            redirect_target = True
            continue
        if token in SEPARATORS:
            expecting = True
            continue
        if token == "for":
            for_header = True
            continue
        if for_header:
            if token == "do":
                for_header = False
                expecting = True
            continue
        if token in RESERVED:
            continue
        if expecting and ASSIGNMENT.match(token):
            continue
        if expecting:
            words.append(token)
            expecting = False
    return words


def executable_path(executable: str, root: Path, environment: dict[str, str]) -> Path | None:
    if executable in BUILTINS:
        return None
    if Path(executable).is_absolute():
        return Path(executable)
    if "/" in executable:
        return root / executable
    found = config.tool_path(executable, environment)
    return Path(found) if found else None


def command_fingerprint(commands: list[str], root: Path, env: dict[str, str]) -> dict[str, object]:
    """Fingerprint executables that a static shell parse can establish precisely."""
    executables = []
    for command in commands:
        for token in command_words(command):
            path = executable_path(token, root, env)
            if path is None:
                if token not in BUILTINS:
                    executables.append({"token": token, "path": None, "missing": True})
                continue
            try:
                metadata = path.stat()
                if not path.is_file() or not os.access(path, os.X_OK):
                    raise OSError("not executable")
                content = hashlib.sha256(path.read_bytes()).hexdigest()
                executables.append({"token": token, "path": str(path.resolve()),
                                    "mode": stat.S_IMODE(metadata.st_mode), "sha256": content})
            except OSError:
                executables.append({"token": token, "path": str(path), "missing": True})
    payload = {"executables": executables}
    payload["digest"] = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return payload
