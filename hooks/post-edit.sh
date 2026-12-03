#!/bin/sh
# PostToolUse(Edit|Write): быстрая обратная связь по тронутому файлу.
#  * линтер САМОГО проекта (ruff из .venv для .py, gofmt для .go) — блокирующая подсказка;
#    ничего не устанавливает и молчит, когда инструмента нет;
#  * локальные правила путей из post-edit.local.sh (корп-оверлей) — предупреждение.
# Путь приходит в tool_input.file_path, затем path.
set -u
. "$(/usr/bin/dirname "$0")/common.sh"
read_input
CWD=$(field .cwd); [ -n "$CWD" ] || CWD=$PWD
FILES=$(field .tool_input.file_path)
[ -n "$FILES" ] || FILES=$(field .tool_input.path)
[ -n "$FILES" ] || exit 0

BLOCK=""; NOTE=""
CHECK_HEALTH=""
OLDIFS=$IFS; IFS='
'
for F in $FILES; do
  case "$F" in /*) ;; *) F="$CWD/$F" ;; esac
  case "$F" in
    "$HOME/.agents/"*|*/.agents/*|*/AGENTS.md|*/AGENTS.MD|*/AGENTS.override.md|*/CLAUDE.md) CHECK_HEALTH=1 ;;
  esac
  [ -f "$F" ] || continue
  ROOT=$(cd "$(/usr/bin/dirname "$F")" 2>/dev/null && "$GIT" rev-parse --show-toplevel 2>/dev/null) || ROOT="$CWD"
  OUT=""
  case "$F" in
    *.py) [ -x "$ROOT/.venv/bin/ruff" ] && OUT=$("$ROOT/.venv/bin/ruff" check --quiet "$F" 2>&1) ;;
    *.go) [ -x /opt/homebrew/bin/gofmt ] && OUT=$(/opt/homebrew/bin/gofmt -l "$F" 2>&1) ;;
  esac
  [ -n "$OUT" ] && BLOCK="$BLOCK
Линтер проекта на $F:
$OUT"
  LOCAL_RULES="$(/usr/bin/dirname "$0")/post-edit.local.sh"
  if [ -f "$LOCAL_RULES" ]; then
    L=$(/bin/sh "$LOCAL_RULES" "$F" 2>/dev/null)
    [ -n "$L" ] && NOTE="$NOTE
$L"
  fi
done
IFS=$OLDIFS

if [ -n "$CHECK_HEALTH" ]; then
  HEALTH=$(health_feedback) || NOTE="$NOTE
$HEALTH"
fi

if [ -n "$BLOCK" ]; then
  printf '%s\n' "$BLOCK" >&2
  exit 2
fi
if [ -n "$NOTE" ]; then
  printf '%s' "$NOTE" | "$JQ" -Rs '{hookSpecificOutput: {hookEventName: "PostToolUse", additionalContext: .}}'
fi
exit 0
