#!/usr/bin/env bash
# PreToolUse(Bash): require the shared staged gate before every `git commit`.
#
# The command text is inspected, never evaluated. Quotes retain argument
# boundaries: `--no-verify` in -m/-F data is not a Git flag, and `echo git
# commit` is not a commit. A dynamic -C target is rejected: a check of any
# guessed directory would not prove that target was checked.
set -euo pipefail

mode="gate"
if [ "${1:-}" = "--classify" ]; then
  mode="classify"
fi

input="$(cat)"
classification="$(printf '%s' "$input" | /usr/bin/python3 -c '
import json, os, posixpath, sys

def lex(command):
    """Split shell simple commands without evaluating substitutions."""
    commands, words, text = [], [], []
    word_started = False
    dynamic = False
    quote = None
    escaped = False
    i = 0
    def finish_word():
        nonlocal text, dynamic, word_started
        if word_started:
            words.append(("".join(text), dynamic))
            text, dynamic, word_started = [], False, False
    def finish_command():
        finish_word()
        if words:
            commands.append(words[:])
            words.clear()
    while i < len(command):
        ch = command[i]
        if escaped:
            if ch == "\n":
                escaped = False; i += 1; continue
            text.append(ch); word_started = True; escaped = False; i += 1; continue
        if quote == "\x27":
            if ch == "\x27": quote = None
            else: text.append(ch); word_started = True
            i += 1; continue
        if quote == "\"":
            if ch == "\"": quote = None
            elif ch == "\\":
                if i + 1 == len(command): return None
                if command[i + 1] == "\n":
                    i += 2; continue
                text.append(command[i + 1]); word_started = True; i += 2; continue
            elif ch == "$" and i + 1 < len(command) and command[i + 1] == "(":
                end = command.find(")", i + 2)
                if end < 0: return None
                dynamic = True; text.append(command[i:end + 1]); word_started = True; i = end + 1; continue
            elif ch in "`$": dynamic = True; text.append(ch); word_started = True
            else: text.append(ch); word_started = True
            i += 1; continue
        if ch == "\\":
            if i + 1 == len(command): return None
            escaped = True
        elif ch in "\x27\"": quote = ch; word_started = True
        elif ch == "\n": finish_command()
        elif ch.isspace(): finish_word()
        elif ch == "#" and not word_started:
            while i < len(command) and command[i] != "\n": i += 1
            continue
        elif ch in ";|&":
            finish_command()
            if i + 1 < len(command) and command[i + 1] == ch and ch in "|&": i += 1
        elif ch in "()":
            finish_command()
            commands.append([("__subshell__", False)])
        elif ch == "$" and i + 1 < len(command) and command[i + 1] == "(":
            end = command.find(")", i + 2)
            if end < 0: return None
            dynamic = True; text.append(command[i:end + 1]); word_started = True; i = end + 1; continue
        elif ch in "`$": dynamic = True; text.append(ch); word_started = True
        else: text.append(ch); word_started = True
        i += 1
    if quote or escaped: return None
    finish_command()
    return commands

def is_assignment(word):
    name, sep, _ = word.partition("=")
    return bool(sep) and name.isidentifier()

def dynamic_path(value, is_dynamic):
    return is_dynamic or value.startswith("~") or any(c in value for c in "*?[")

VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix", "--config-env"}

def command_index(words):
    i = 0
    while i < len(words) and is_assignment(words[i][0]): i += 1
    return i

def alternate_git_state(words, start):
    i = start
    while i < len(words) and is_assignment(words[i][0]):
        if words[i][0].split("=", 1)[0] in {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}:
            return "alternate Git state"
        i += 1
    return None

def command_start(words):
    """Skip non-evaluating shell prefixes without executing their command."""
    i = command_index(words)
    controls = {"!", "{", "}", "if", "then", "do", "else", "elif", "fi", "done", "while", "until"}
    while i < len(words):
        value, dynamic = words[i]
        if dynamic:
            return i, "dynamic command name"
        base = value.rsplit("/", 1)[-1]
        if value in controls:
            i += 1
            continue
        if base == "command":
            i += 1
            while i < len(words) and words[i][0].startswith("-"):
                if words[i][0] == "--":
                    i += 1
                    break
                i += 1
            continue
        if base == "time":
            i += 1
            while i < len(words) and words[i][0].startswith("-"):
                if words[i][0] in {"-o", "--output"}:
                    i += 2
                else:
                    i += 1
            continue
        if base in {"exec", "nohup"}:
            i += 1
            while i < len(words) and words[i][0].startswith("-"):
                i += 1
            continue
        if base == "nice":
            i += 1
            while i < len(words) and words[i][0].startswith("-"):
                if words[i][0] in {"-n", "--adjustment"}:
                    i += 2
                else:
                    i += 1
            continue
        if base == "env":
            i += 1
            while i < len(words) and (is_assignment(words[i][0]) or words[i][0].startswith("-")):
                option = words[i][0]
                if is_assignment(option):
                    if option.split("=", 1)[0] in {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}:
                        return i, "alternate Git state"
                    i += 1
                elif option in {"-C", "--chdir"} or option.startswith("--chdir="):
                    return i, "env changes working directory"
                elif option in {"-S", "--split-string"} or option.startswith("--split-string="):
                    return i, "dynamic env command"
                elif option in {"-u", "--unset"}:
                    i += 2
                elif option == "-P":
                    i += 2
                else:
                    i += 1
            continue
        return i, None
    return i, None

def shell_script(words):
    i, prefix_reason = command_start(words)
    if prefix_reason:
        return None
    if i >= len(words) or words[i][0].rsplit("/", 1)[-1] not in {"sh", "bash", "zsh"}: return None
    i += 1
    while i < len(words):
        value, is_dynamic = words[i]
        if value in {"-c", "--command"} or (value.startswith("-") and not value.startswith("--") and "c" in value[1:]):
            if i + 1 >= len(words): return "", True
            return words[i + 1]
        if value.startswith("-"):
            i += 1
            continue
        return None
    return None

def commit_argument_reason(words):
    valued = {"-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message",
              "--author", "--date", "-t", "--template", "--trailer", "--fixup", "--squash"}
    changed_index = {"-a", "--all", "-o", "--only", "-i", "--include", "-p", "--patch"}
    i = 0
    while i < len(words):
        value, dynamic = words[i]
        if value in valued:
            i += 2
            continue
        if any(value.startswith(option + "=") for option in valued if option.startswith("--")):
            i += 1
            continue
        if len(value) > 2 and value[:2] in {"-m", "-F", "-C", "-c", "-t"}:
            i += 1
            continue
        if dynamic:
            return "dynamic commit arguments"
        if value == "--":
            return "commit changes the staged set" if i + 1 < len(words) else None
        if (value in changed_index or value.startswith(("--only=", "--include=", "--pathspec-from-file"))
                or (value.startswith("-") and not value.startswith("--") and any(c in value[1:] for c in "aoip"))
                or not value.startswith("-")):
            return "commit changes the staged set"
        i += 1
    return None

def commit_root(words, cwd):
    assignment_reason = alternate_git_state(words, 0)
    if assignment_reason: return cwd, assignment_reason
    i, prefix_reason = command_start(words)
    if prefix_reason: return cwd, prefix_reason
    if i >= len(words) or words[i][0].rsplit("/", 1)[-1] not in {"git", "git.exe"} or words[i][1]: return None
    i += 1; root = cwd
    while i < len(words):
        value, is_dynamic = words[i]
        if value == "--":
            i += 1
            return (root, None) if i < len(words) and words[i][0] == "commit" else None
        path = None
        if value == "-C":
            if i + 1 >= len(words): return root, "-C without a path"
            path, path_dynamic = words[i + 1]
            if dynamic_path(path, path_dynamic): return root, "dynamic -C target"
            i += 2
        elif value.startswith("-C") and value != "-C":
            path = value[2:]
            if dynamic_path(path, is_dynamic): return root, "dynamic -C target"
            i += 1
        elif value == "-c":
            if i + 1 >= len(words): return root, "-c without a setting"
            setting, setting_dynamic = words[i + 1]
            if setting_dynamic or setting.split("=", 1)[0].startswith("alias."):
                return root, "dynamic git alias"
            i += 2
        elif value.startswith("-c") and value != "-c":
            setting = value[2:]
            if is_dynamic or setting.split("=", 1)[0].startswith("alias."):
                return root, "dynamic git alias"
            i += 1
        elif value == "--config-env" or value.startswith("--config-env="):
            setting = words[i + 1][0] if value == "--config-env" and i + 1 < len(words) else value.split("=", 1)[-1]
            if setting.split("=", 1)[0].startswith("alias."):
                return root, "dynamic git alias"
            i += 2 if value == "--config-env" else 1
        elif value in {"--git-dir", "--work-tree"} or value.startswith("--git-dir=") or value.startswith("--work-tree="):
            return root, "alternate Git state"
        elif value in VALUE_OPTIONS: i += 2
        elif value.startswith("-"): i += 1
        elif value == "commit":
            return root, commit_argument_reason(words[i + 1:])
        else: return None
        if path is not None: root = posixpath.normpath(path if posixpath.isabs(path) else posixpath.join(root, path))
    return None

def hidden_git_commit(words, cwd):
    """Find a literal Git suffix after a wrapper we do not model.

    Pure text consumers are excluded only after dynamic substitutions have
    already been rejected by collect().
    """
    i, prefix_reason = command_start(words)
    if prefix_reason:
        return None
    if i >= len(words): return None
    if words[i][0].rsplit("/", 1)[-1] in {"echo", "printf", "grep", "rg"}:
        return None
    for start in range(i + 1, len(words)):
        value, dynamic = words[start]
        if dynamic or value.rsplit("/", 1)[-1] not in {"git", "git.exe"}:
            continue
        found = commit_root(words[start:], cwd)
        if found is not None:
            return "unrecognized command wrapper"
    return None

def collect(commands, cwd):
    roots = []
    def might_commit(words):
        i, prefix_reason = command_start(words)
        if i >= len(words): return False
        command, dynamic = words[i]
        if prefix_reason: return any(value == "commit" for value, _ in words[i + 1:])
        if dynamic or command.rsplit("/", 1)[-1] in {"git", "git.exe"}:
            return any(value == "commit" for value, _ in words[i + 1:])
        if command == "eval":
            return any("git" in value and "commit" in value for value, _ in words[i + 1:])
        wrapped = shell_script(words)
        return bool(wrapped and "commit" in wrapped[0])
    commit_may_follow = any(might_commit(words) for words in commands)
    for words in commands:
        if commit_may_follow and words == [("__subshell__", False)]:
            return roots, "subshell changes working directory"
        raw_i = command_index(words)
        if raw_i < len(words) and words[raw_i][0] == "for":
            if any(dynamic for _, dynamic in words[raw_i + 1:]):
                return roots, "dynamic command substitution"
            continue
        i, prefix_reason = command_start(words)
        if prefix_reason and any(value == "commit" for value, _ in words[i + 1:]):
            return roots, prefix_reason
        if i < len(words) and words[i][1] and any(value == "commit" for value, _ in words[i + 1:]):
            return roots, "dynamic command name"
        if i < len(words) and words[i][0] == "eval" and any("git" in value and "commit" in value for value, _ in words[i + 1:]):
            return roots, "eval command"
        if commit_may_follow and i < len(words) and words[i][0] in {"cd", "pushd", "popd"}:
            return roots, "shell changes working directory"
        if any(is_dynamic and "git" in value and "commit" in value for value, is_dynamic in words):
            return roots, "dynamic command substitution"
        wrapped = shell_script(words)
        if wrapped is not None:
            script, script_dynamic = wrapped
            if script_dynamic:
                return roots, "dynamic shell wrapper"
            nested = lex(script)
            if nested is None:
                return roots, "unparseable shell wrapper"
            nested_roots, reason = collect(nested, cwd)
            if reason: return roots, reason
            for root in nested_roots:
                if root not in roots: roots.append(root)
            continue
        found = commit_root(words, cwd)
        if found is None:
            hidden_reason = hidden_git_commit(words, cwd)
            if hidden_reason: return roots, hidden_reason
            continue
        root, reason = found
        if reason: return roots, reason
        if root not in roots: roots.append(root)
    return roots, None

try:
    payload = json.load(sys.stdin)
    command = payload.get("tool_input", {}).get("command", "") or ""
    session_id = payload.get("session_id", "") or ""
    cwd = payload.get("cwd") or os.getcwd()
    if not isinstance(cwd, str): cwd = os.getcwd()
except (AttributeError, TypeError, ValueError):
    print(json.dumps({"kind": "pass"})); raise SystemExit(0)
parsed = lex(command)
if parsed is None:
    print(json.dumps({"kind": "pass"})); raise SystemExit(0)
roots, reason = collect(parsed, os.path.abspath(cwd))
if reason:
    print(json.dumps({"kind": "ambiguous", "reason": reason, "session_id": session_id})); raise SystemExit(0)
print(json.dumps({"kind": "commit" if roots else "pass", "roots": roots, "session_id": session_id}))
')"

if [ "$mode" = "classify" ]; then
  printf '%s\n' "$classification"
  exit 0
fi

kind="$(printf '%s' "$classification" | /usr/bin/python3 -c 'import json,sys; print(json.load(sys.stdin)["kind"])')"
if [ "$kind" = "pass" ]; then exit 0; fi
if [ "$kind" = "ambiguous" ]; then
  reason="$(printf '%s' "$classification" | /usr/bin/python3 -c 'import json,sys; print(json.load(sys.stdin)["reason"])')"
  echo "❌ git commit заблокирован: невозможно статически определить цель ($reason)." >&2
  exit 2
fi

agents_home="${AGENTS_HOME:-$HOME/.agents}"
runner="$agents_home/hooks/gate.py"
if [ ! -x "$runner" ]; then
  echo "❌ git commit заблокирован: отсутствует общий runner $runner." >&2
  exit 2
fi
while IFS= read -r -d '' root; do
  [ -n "$root" ] || continue
  args=(run --root "$root" --mode staged)
  if ! result="$(/usr/bin/python3 "$runner" "${args[@]}")"; then
    echo "❌ make check не подтверждён общим runner; коммит заблокирован." >&2
    printf '%s\n' "$result" >&2
    exit 2
  fi
  status="$(printf '%s' "$result" | /usr/bin/python3 -c 'import json,sys
try: print(json.load(sys.stdin).get("status", ""))
except (TypeError, ValueError): print("")')"
  if [ "$status" != "passed" ]; then
    echo "❌ make check не подтверждён для staged-состояния; коммит заблокирован." >&2
    printf '%s\n' "$result" >&2
    exit 2
  fi
done < <(printf '%s' "$classification" | /usr/bin/python3 -c 'import json,sys; sys.stdout.write("\0".join(json.load(sys.stdin)["roots"]) + "\0")')
