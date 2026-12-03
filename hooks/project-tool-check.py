#!/usr/bin/python3
"""Dispatch an existing repository tool check from the trusted shared gate registry."""
import json
import os
import signal
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True

from helpers.config import resolve, runtime_environment, trusted_home_tool_check
from git_environment import git_environment


def run(payload, registry=None):
    if not isinstance(payload, dict) or not isinstance(payload.get('tool_input'), dict):
        raise ValueError('invalid tool hook payload')
    tool_input = payload['tool_input']
    base = Path(payload.get('cwd') or os.getcwd())
    location = Path(tool_input.get('workdir') or base)
    cwd = (location if location.is_absolute() else base / location).resolve()
    found = subprocess.run(['/usr/bin/git', '-C', str(cwd), 'rev-parse', '--show-toplevel'],
                           capture_output=True, text=True, env=git_environment(), check=False)
    if found.returncode:
        return 0
    root = Path(found.stdout.strip()).resolve()
    entry = resolve(root, registry)
    check = (entry or {}).get('pre_tool_check')
    if not check:
        return 0
    target = root / check['path']
    if (not target.is_file() or not os.access(target, os.X_OK)
            or not (root in target.resolve().parents or trusted_home_tool_check(check['path']))):
        raise ValueError('registered project tool check is unavailable: ' + str(target))
    scoped_payload = dict(payload, cwd=str(cwd))
    with subprocess.Popen([str(target)], stdin=subprocess.PIPE, text=True, cwd=root,
                          env=runtime_environment(), start_new_session=True) as process:
        try:
            process.communicate(json.dumps(scoped_payload), timeout=check['timeout'])
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            raise
        if process.returncode:
            print('Registered project check failed with exit ' + str(process.returncode), file=sys.stderr)
            return 2
    return 0


def main():
    try:
        return run(json.load(sys.stdin))
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired) as error:
        print('Project tool check failed: ' + str(error), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
