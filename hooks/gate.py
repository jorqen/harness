#!/usr/bin/python3
"""Run registered checks once; keep all execution artifacts within one /tmp lifetime."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True

from helpers import config
from helpers import commands as command_tools
import snapshot

PASS = 'passed'
ENVIRONMENT = ('PATH', 'HOME', 'LANG', 'LC_ALL', 'CC', 'CXX', 'CGO_ENABLED', 'GOFLAGS',
               'GOTOOLCHAIN', 'GOPROXY', 'RUSTFLAGS', 'RUSTUP_TOOLCHAIN', 'CARGO_HOME',
               'PYTHONPATH', 'VIRTUAL_ENV', 'NODE_OPTIONS', 'DOCKER_HOST')


class CheckError(RuntimeError):
    pass


class Cancelled(Exception):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                    separators=(',', ':')).encode()).hexdigest()


def dependency_fingerprint(root, entry, env, selected=()):
    """Hash explicit inputs; inventory shared installations without copying them."""
    def inventory(path, content, seen=None):
        seen = set() if seen is None else seen
        path = Path(path)
        if path.is_symlink():
            target = path.resolve(strict=True)
            if target in seen:
                raise CheckError('cyclic dependency: ' + str(path))
            return ['link', os.readlink(path), inventory(target, content, seen | {target})]
        info = path.stat()
        if path.is_file():
            value = hashlib.sha256(path.read_bytes()).hexdigest() if content else [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
            return ['file', stat.S_IMODE(info.st_mode), value]
        if path.is_dir():
            return ['dir', {p.name: inventory(p, content, seen) for p in sorted(path.iterdir())
                            if p.name not in {'__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache', '.DS_Store',
                                              '.vite', '.vite-temp'}}]
        raise CheckError('unsupported dependency file type: ' + str(path))

    def actual(value):
        p = Path(value).expanduser()
        return p if p.is_absolute() else root / p

    dependencies = {p: inventory(actual(p), True) for p in entry.get('dependencies', [])}
    shared = {}
    for p in entry.get('shared_paths', []) + entry.get('optional_shared_paths', []):
        source = actual(p)
        if not source.exists():
            if p in entry.get('optional_shared_paths', []):
                shared[p] = ['missing']
                continue
            raise CheckError('declared shared dependency is missing: ' + str(source))
        # Build outputs are explicitly distinct from dependency installations.
        shared[p] = str(source.resolve()) if p in entry.get('mutable_paths', []) else inventory(source, False)
    names = set(ENVIRONMENT) | set(entry.get('environment', []))
    tools = {}
    for name in ('python3', 'git', 'make', 'go', 'gofmt', 'goimports', 'cargo', 'rustc', 'node', 'npm', 'clang'):
        executable = config.tool_path(name, env)
        if executable:
            path = Path(executable).resolve()
            info = path.stat()
            tools[name] = [str(path), info.st_size, info.st_mtime_ns]
    # Hash environment values only for the current invocation.
    executed = [item[1] for item in selected] if selected else [entry['command']]
    if entry.get('prepare'):
        executed.append(entry['prepare'])
    executable_inputs = command_tools.command_fingerprint(executed, root, env)
    return digest({'dependencies': dependencies, 'shared': shared,
                   'tools': tools, 'python': sys.version,
                   'executables': executable_inputs,
                   'environment': {name: env.get(name) for name in sorted(names)}})


def validate_snapshot_links(selected, root, entry):
    """An external link is a dependency, not part of an isolated source tree."""
    declared = []
    for value in entry.get('dependencies', []) + entry.get('shared_paths', []) + entry.get('optional_shared_paths', []):
        path = Path(value).expanduser()
        declared.append(Path(os.path.abspath(path if path.is_absolute() else root / path)))
    entries = selected['entries']
    root_text = str(root)
    for name, target in snapshot.symlink_targets(selected).items():
        candidate = posixpath.normpath(posixpath.join(root_text, posixpath.dirname(name), target))
        absolute_link = posixpath.isabs(target)
        seen = {name}
        while candidate.startswith(root_text + '/'):
            relative = candidate[len(root_text) + 1:]
            parts = relative.split('/')
            replacement = None
            for index in range(len(parts)):
                prefix = '/'.join(parts[:index + 1])
                linked = entries.get(prefix)
                if linked and linked['kind'] == 'symlink':
                    if prefix in seen:
                        raise CheckError('cyclic snapshot link: ' + name)
                    seen.add(prefix)
                    absolute_link = absolute_link or posixpath.isabs(linked['target'])
                    replacement = posixpath.normpath(posixpath.join(root_text, posixpath.dirname(prefix),
                                                                  linked['target'], *parts[index + 1:]))
                    break
            if replacement is None:
                break
            candidate = replacement
        within = candidate == root_text or candidate.startswith(root_text + '/')
        relative = candidate[len(root_text) + 1:] if within else ''
        included = within and (candidate == root_text or relative in entries or relative in selected.get('directories', {})
                               or any(path.startswith(relative + '/') for path in entries))
        if included and not absolute_link:
            continue
        resolved = Path(candidate)
        if not any(resolved == dependency or dependency in resolved.parents for dependency in declared):
            raise CheckError('snapshot link needs an explicitly declared dependency: ' + repr(name))


def actual_root(path):
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        raise CheckError('root is not a directory: ' + str(root))
    done = subprocess.run(['/usr/bin/git', '-C', str(root), 'rev-parse', '--show-toplevel'],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, env=config.git_environment())
    return Path(os.fsdecode(done.stdout.rstrip(b'\n'))) if done.returncode == 0 else root


def resolve_entry(root):
    # Validate the entire registry before allowing a Makefile fallback.
    entry = config.resolve(root)
    if entry is not None:
        return entry
    makefile = root / 'Makefile'
    if makefile.is_file() and re.search(r'(?m)^check\s*:', makefile.read_text(errors='replace')):
        return {'kind': 'git' if (root / '.git').exists() else 'files', 'command': 'make check',
                'timeout': 600, 'shared_paths': [], 'dependencies': [],
                'environment': [], 'addons': {}}
    return None


def selected_commands(entry, addons):
    commands = [('check', entry['command'], entry.get('timeout', 600))]
    for name in addons:
        if name in entry.get('addons', {}):
            addition = entry['addons'][name]
            commands.append((name, addition['command'], addition.get('timeout', entry.get('timeout', 600))))
    return commands


def terminate_group(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        pass
    # The leader may exit while a descendant ignores SIGTERM.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=2)


def link_dependencies(root, destination, entry):
    for value in entry.get('shared_paths', []) + entry.get('optional_shared_paths', []):
        target, source = destination / value, root / value
        if value in entry.get('optional_shared_paths', []) and not source.exists():
            continue
        if target.exists() or target.is_symlink():
            raise CheckError('dependency overlaps snapshot: ' + value)
        target.parent.mkdir(parents=True, exist_ok=True)
        if destination.resolve() not in target.parent.resolve().parents and target.parent.resolve() != destination.resolve():
            raise CheckError('dependency escapes snapshot: ' + value)
        target.symlink_to(source.resolve(strict=True), target_is_directory=source.is_dir())


@contextlib.contextmanager
def resource_guard(resource):
    # A directory inode is stable across config file replacement. Serializing all
    # declared resources conservatively needs no persistent lock files or daemon.
    if not resource:
        yield
        return
    descriptor = os.open(Path(__file__).resolve().parent, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def execute(command, root, timeout, env):
    print('$ ' + command, file=sys.stderr, flush=True)
    process = subprocess.Popen(['/bin/sh', '-c', command], cwd=root, env=env,
                               stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr,
                               start_new_session=True)
    try:
        code = process.wait(timeout=timeout)
        terminate_group(process)
        return (PASS if code == 0 else 'failed'), code
    except subprocess.TimeoutExpired:
        terminate_group(process)
        print('[timed out after %s seconds; process group terminated]' % timeout, file=sys.stderr)
        return 'timed_out', 124
    except BaseException:
        terminate_group(process)
        raise


def diff_command(root, mode):
    """Use the current Git comparison, without a task baseline or stored status."""
    argv = ['/usr/bin/git', '-C', str(root), 'diff', '--no-ext-diff', '--no-textconv', '--check']
    exists = subprocess.run(['/usr/bin/git', '-C', str(root), 'rev-parse', '--verify', 'HEAD'],
                            capture_output=True, env=config.git_environment(), check=False).returncode == 0
    if mode == 'staged':
        argv += ['--cached']
    elif mode == 'working':
        if exists:
            argv += ['HEAD']
        else:
            argv += ['--cached']
    elif exists:
        parent = subprocess.run(['/usr/bin/git', '-C', str(root), 'rev-parse', '--verify', 'HEAD^'],
                                capture_output=True, env=config.git_environment(), check=False)
        if parent.returncode == 0:
            argv += ['HEAD^', 'HEAD']
        else:
            # Git's empty tree hash is computed, not written into a store.
            empty = subprocess.check_output(['/usr/bin/git', '-C', str(root), 'hash-object', '-t', 'tree', '--stdin'],
                                             input=b'', env=config.git_environment()).decode().strip()
            argv += [empty, 'HEAD']
    argv += ['--']
    return shlex.join(argv)


def verify_one(root, entry, requested_mode, addons):
    mode = requested_mode if entry['kind'] == 'git' else 'working'
    commands = selected_commands(entry, addons)
    selected = snapshot.capture(root, mode=mode, kind=entry['kind'], exclude=config.snapshot_excludes(entry))
    validate_snapshot_links(selected, root, entry)
    env = config.runtime_environment()
    environment = dependency_fingerprint(root, entry, env, commands)
    result = {'root': str(root), 'mode': mode, 'requested_mode': requested_mode, 'status': 'failed',
              'selected_addons': [name for name in addons if name in entry.get('addons', {})], 'steps': []}
    with resource_guard(entry.get('resource')):
        if (resolve_entry(root) != entry or not snapshot.assert_unchanged(selected)
                or environment != dependency_fingerprint(root, entry, env, commands)):
            raise CheckError('inputs changed while waiting for the shared resource')
        with tempfile.TemporaryDirectory(prefix='agents-check-', dir='/tmp') as temporary:
            execution_root = root
            materialization = None
            if mode in ('staged', 'head'):
                execution_root = Path(temporary) / 'tree'
                materialization = snapshot.materialize(selected, execution_root)
                link_dependencies(root, execution_root, entry)
            execution_env = dict(env, GOLANGCI_LINT_CACHE=str(Path(temporary) / 'golangci-lint-cache'))
            steps = list(commands)
            if entry.get('prepare'):
                steps.insert(0, ('prepare', entry['prepare'], entry.get('timeout', 600)))
            if entry['kind'] == 'git':
                steps.insert(0, ('git-diff', diff_command(root, mode), min(60, entry.get('timeout', 600))))
            for name, command, timeout in steps:
                result['status'], code = execute(command, execution_root, timeout, execution_env)
                result['steps'].append({'name': name, 'command': command, 'status': result['status'], 'exit_code': code})
                if result['status'] != PASS:
                    break
            if (resolve_entry(root) != entry or not snapshot.assert_unchanged(selected)
                    or (materialization is not None and not snapshot.verify_materialized(selected, execution_root, materialization))
                    or environment != dependency_fingerprint(root, entry, env, commands)):
                result.update(status='stale', error='inputs changed during checks')
    # Later roots can invalidate an earlier result; retain only its in-process
    # identity for the final comparison, not another copy of every input blob.
    selected.pop('_contents', None)
    return result, (root, entry, selected, env, commands, environment)


def run(roots, mode='working', addons=()):
    addons = tuple(dict.fromkeys(addons))
    profiles = [(actual_root(root), None) for root in roots]
    profiles = list(dict.fromkeys(profiles))
    profiles = [(root, resolve_entry(root)) for root, _ in profiles]
    available = {name for _, entry in profiles if entry for name in entry.get('addons', {})}
    unknown = set(addons) - available
    if unknown:
        raise config.ConfigurationError('unknown addon: ' + ', '.join(sorted(unknown)))
    results, checked = [], []
    for root, entry in profiles:
        if entry is None:
            result = {'root': str(root), 'status': 'not_configured', 'error': 'project gate is not configured'}
        else:
            try:
                result, identity = verify_one(root, entry, mode, addons)
                checked.append((result, identity))
            except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.SubprocessError) as error:
                result = {'root': str(root), 'status': 'check_error', 'error': str(error)}
        results.append(result)
    for result, (root, entry, selected, env, commands, environment) in checked:
        if result['status'] != PASS:
            continue
        try:
            current = (resolve_entry(root) == entry and snapshot.assert_unchanged(selected)
                       and environment == dependency_fingerprint(root, entry, env, commands))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            current = False
        if not current:
            result.update(status='stale', error='inputs changed after this root was checked')
    return {'status': next((item['status'] for item in results if item['status'] != PASS), PASS), 'results': results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    selected = actions.add_parser('run')
    selected.add_argument('--root', action='append', required=True)
    selected.add_argument('--mode', choices=('working', 'staged', 'head'), default='working')
    selected.add_argument('--addon', action='append', default=[])
    args = parser.parse_args(argv)

    def cancelled(signum, frame):
        raise Cancelled('check interrupted')

    previous = {number: signal.signal(number, cancelled) for number in (signal.SIGTERM, signal.SIGINT)}
    try:
        result = run(args.root, args.mode, args.addon)
    except config.ConfigurationError as error:
        result = {'status': 'configuration_error', 'error': str(error), 'results': []}
    except Cancelled as error:
        result = {'status': 'failed', 'error': str(error), 'results': []}
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.SubprocessError) as error:
        result = {'status': 'check_error', 'error': str(error), 'results': []}
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['status'] == PASS else 2


if __name__ == '__main__':
    raise SystemExit(main())
