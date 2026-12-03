"""Git commands in a snapshot are scoped by their explicit root and index."""
import os


GIT_STATE_VARIABLES = frozenset((
    'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY',
    'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_COMMON_DIR', 'GIT_CEILING_DIRECTORIES',
    'GIT_PREFIX', 'GIT_NAMESPACE', 'GIT_CONFIG_COUNT', 'GIT_CONFIG_PARAMETERS',
))


def git_environment(environment=None, overrides=None):
    result = dict(os.environ if environment is None else environment)
    for name in list(result):
        if name in GIT_STATE_VARIABLES or name.startswith(('GIT_CONFIG_KEY_', 'GIT_CONFIG_VALUE_')):
            result.pop(name)
    if overrides:
        result.update(overrides)
    return result


if __name__ == '__main__':
    import sys
    os.execve(sys.argv[1], sys.argv[1:], git_environment())
