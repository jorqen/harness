#!/opt/homebrew/bin/python3
"""Render current instruction routes and skill metadata without storing task state."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True


def render_context(cwd, *, agents_home):
    from project_context import discover
    catalog = discover(Path(cwd), Path(agents_home))
    context = catalog['context']
    lines, errors = [], list(catalog['errors'])
    if not context:
        return ''.join('Оснастка: ' + error + '\n' for error in errors), errors
    instruction_paths = []
    # Supported clients load the global entry natively, including inside agents_home.
    seen = {(Path(agents_home) / 'AGENTS.md').resolve()}
    for item in context['instructions']:
        original = Path(item['path']).resolve()
        if original not in seen:
            instruction_paths.append(item['path'])
            seen.add(original)
    if instruction_paths:
        lines.append('Применимые инструкции: пути не означают загрузку; прочитай отсутствующие в контексте.')
        lines.extend('- ' + path for path in instruction_paths)
    lines.append('Активный проект: ' + context['active_root'])
    lines.append('Самостоятельные блоки: ~/.agents/skills/remote-agents/SKILL.md — выбор удалённого исполнителя и native fallback; hook сеть не проверяет.')
    lines.append('Каталог проектных навыков — актуальные оригиналы через ~/.agents/bin/project-skills; '
                 'при смене проекта передавай его фактический --cwd. Перед применением используй общий навык project-skills.')
    for skill in catalog['skills']:
        lines.append(json.dumps({key: skill[key] for key in
                                 ('id', 'name', 'description', 'scope_label', 'entry_path', 'package_sha256', 'implicit_allowed')},
                                ensure_ascii=False))
    if not catalog['skills']:
        lines.append('В текущей области проектных навыков нет.')
    if errors:
        lines.extend('Оснастка: ' + error for error in errors)
    return '\n'.join(lines) + '\n', errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--agents-home', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--subagent', action='store_true')
    args = parser.parse_args()
    try:
        payload = json.load(sys.stdin)
        body, errors = render_context(payload.get('cwd') or os.getcwd(), agents_home=args.agents_home)
        if args.subagent:
            print(json.dumps({'hookSpecificOutput': {'hookEventName': 'SubagentStart', 'additionalContext': body}}, ensure_ascii=False))
        else:
            print(body, end='')
        return 0 if args.subagent else (1 if errors else 0)
    except (OSError, ValueError, KeyError, ImportError) as error:
        message = 'Оснастка: project context failed: ' + str(error)
        if args.subagent:
            print(json.dumps({'hookSpecificOutput': {'hookEventName': 'SubagentStart', 'additionalContext': message}}, ensure_ascii=False))
        else:
            print(message)
        return 0 if args.subagent else 1


if __name__ == '__main__':
    raise SystemExit(main())
