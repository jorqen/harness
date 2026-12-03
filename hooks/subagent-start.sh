#!/bin/sh
# The same read-only routes and catalog, in the native SubagentStart envelope.
set -u
. "$(/usr/bin/dirname "$0")/common.sh"
read_input
printf '%s' "$IN" | /opt/homebrew/bin/python3 "$HOOKS_DIR/context_session.py" --agents-home "$AGENTS_HOME" --subagent
