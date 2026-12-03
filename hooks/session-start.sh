#!/bin/sh
# Both clients receive only the current read-only project context.
set -u
. "$(/usr/bin/dirname "$0")/common.sh"
read_input
if ! printf '%s' "$IN" | /opt/homebrew/bin/python3 "$HOOKS_DIR/context_session.py" --agents-home "$AGENTS_HOME"; then
  printf '%s\n' 'session-start: project context is incomplete; resolve the reported errors before using project skills' >&2
fi
exit 0
