#!/bin/sh
# Общая часть хуков Kimi Code.
# Подключается через `. "$(dirname "$0")/common.sh"` после `set -u`.
#
# Контракт хуков: JSON на stdin (session_id, cwd, transcript_path,
# hook_event_name, prompt, tool_input…), «exit 2 + stderr» = заблокировать/продолжить ход,
# plain-text на stdout у SessionStart = добавить контекст.
# Общие JSON поля и обратная связь structural health.
#
# PATH у приложений голый (/usr/bin:/bin:/usr/sbin:/sbin) — только абсолютные пути.
JQ=/usr/bin/jq
GIT=/usr/bin/git
PY=/usr/bin/python3
AGENTS_HOME="${AGENTS_HOME:-$HOME/.agents}"
HOOKS_DIR="$AGENTS_HOME/hooks"

read_input() { IN=$(/bin/cat); }

# field '.cwd' → строка или пусто; работает и по вложенным путям ('.tool_input.command').
field() { printf '%s' "$IN" | "$JQ" -r "$1 // \"\"" 2>/dev/null; }

# Structural health checks current configuration without saving a receipt.
# Fixture HOME directories have no installed kernel unless explicitly enabled.
health_feedback() {
  [ -f "$HOME/.agents/AGENTS.md" ] || [ "${AGENTS_HEALTH_ENABLE:-}" = 1 ] || return 0
  HEALTH_OUT=$("$PY" "$HOOKS_DIR/health.py" check --agents-home "$AGENTS_HOME" --context "${CWD:-$PWD}" --quiet 2>&1)
  HEALTH_CODE=$?
  [ "$HEALTH_CODE" = 0 ] && return 0
  [ -n "$HEALTH_OUT" ] || HEALTH_OUT="Оснастка: structural check did not return a result"
  printf '%s\n' "$HEALTH_OUT"
  return "$HEALTH_CODE"
}
