#!/bin/sh
# Dispatch only the existing check declared for the current repository.
set -u
. "$(/usr/bin/dirname "$0")/common.sh"
exec "$PY" "$HOOKS_DIR/project-tool-check.py"
