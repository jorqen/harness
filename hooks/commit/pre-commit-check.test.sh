#!/usr/bin/env bash
# Regression tests for the non-evaluating command parser.
set -uo pipefail

HOOK="$(cd "$(dirname "$0")" && pwd)/pre-commit-check.sh"
failed=0

classify() {
  local command="$1"
  printf '%s' "$command" | /usr/bin/python3 -c 'import json,sys; print(json.dumps({"session_id":"test-session", "tool_input":{"command":sys.stdin.read()}}))' | "$HOOK" --classify
}

classify_from_cwd() {
  local cwd="$1" command="$2"
  printf '%s' "$command" | /usr/bin/python3 -c 'import json,sys; print(json.dumps({"cwd":sys.argv[1], "tool_input":{"command":sys.stdin.read()}}))' "$cwd" | "$HOOK" --classify
}

check() { # check <kind> <roots, empty for pass> <command>
  local want_kind="$1" want_roots="$2" command="$3" got kind roots
  got="$(classify "$command")"
  kind="$(printf '%s' "$got" | /usr/bin/python3 -c 'import json,sys; print(json.load(sys.stdin)["kind"])')"
  roots="$(printf '%s' "$got" | /usr/bin/python3 -c 'import json,sys; print(",".join(json.load(sys.stdin).get("roots", [])))')"
  if [ "$kind" = "$want_kind" ] && [ "$roots" = "$want_roots" ]; then
    printf '  ok   %-9s %s\n' "$want_kind" "$command"
  else
    printf '  ПЛОХО ждали %-9s [%s], получили %-9s [%s]: %s\n' "$want_kind" "$want_roots" "$kind" "$roots" "$command" >&2
    failed=1
  fi
}

cwd="$(pwd -P)"
echo "коммиты и статические -C цели:"
check commit "$cwd" 'git commit -m "правка"'
payload_cwd="/tmp/lyricflow payload cwd"
payload_root="$(classify_from_cwd "$payload_cwd" 'git commit -m "payload cwd"' | /usr/bin/python3 -c 'import json,sys; print(json.load(sys.stdin)["roots"][0])')"
if [ "$payload_root" = "$payload_cwd" ]; then
  echo "  ok   payload cwd задаёт корень commit"
else
  echo "  ПЛОХО payload cwd потерян: $payload_root" >&2
  failed=1
fi
check commit /tmp/wt 'git -C /tmp/wt commit -m "из worktree"'
check commit /tmp/next 'git -C /tmp -C next commit -m "последовательный -C"'
check commit "$cwd" 'git -C "" commit -m "пустая цель"'
check commit "$cwd" 'git commit -m "сообщение про --no-verify внутри текста"'
check commit "$cwd" "git commit -F '--no-verify'"
check commit "$cwd" 'git commit -m "escaped \"--no-verify\" data"'
check commit "$cwd" 'git commit --no-verify -m "обход не отменяет общий гейт"'
check commit "$cwd" 'GIT_AUTHOR_NAME=bot /usr/bin/git -c user.name=bot commit -m "с окружением"'
check commit "$cwd" 'make check && git commit -F msg.txt'
check commit "$cwd" 'git add -A; git commit -m "две команды"'
check commit "$cwd" $'git status\ngit commit -m "новая строка"'
check commit "$cwd" "sh -c 'git commit -m wrapped'"
check commit "$cwd" "sh -lc 'git commit -m wrapped'"
check commit "$cwd" "git commit -m '-a'"
check commit "$cwd" "git commit -F '--only'"
check commit "$cwd" '/usr/bin/env git commit -m "через env"'
check commit "$cwd" 'env -u FOO git commit -m "через env"'
check commit "$cwd" $'git \\\ncommit -m "перенос строки"'
check commit "$cwd" '! git commit -m "префикс"'
check commit "$cwd" '{ git commit -m "префикс"; }'
check commit "$cwd" 'if git commit -m "префикс"; then true; fi'
check commit "$cwd" 'command -- git commit -m "префикс"'
check commit "$cwd" 'time git commit -m "префикс"'
check commit "$cwd" 'while git commit -m "обёртка"; do break; done'
check commit "$cwd" 'until git commit -m "обёртка"; do break; done'
check commit "$cwd" 'exec git commit -m "обёртка"'
check commit "$cwd" 'env -P /tmp git commit -m "обёртка"'
check commit "$cwd" 'nohup git commit -m "обёртка"'
check commit "$cwd" 'nice git commit -m "обёртка"'

echo "не-коммиты и динамическая цель:"
check pass '' 'echo "не забыть git commit потом"'
check pass '' 'git log --oneline -5'
check pass '' 'grep -rn "git commit" docs/'
check pass '' 'make check'
check pass '' 'echo "git commit" # комментарий с git commit'
check pass '' 'echo git commit'
check pass '' "printf '%s' 'git commit'"
check pass '' "grep 'git commit' docs/README.md"
check pass '' 'echo "(git commit)"'
check pass '' 'cd subdir'
check pass '' 'time echo "git commit"'
check pass '' 'command -- echo "git commit"'
check pass '' 'exec echo git commit'
check pass '' 'nohup echo git commit'
check pass '' 'nice echo git commit'
check pass '' 'env -P /usr/bin:/bin echo git commit'
check pass '' 'while echo git commit; do break; done'
check pass '' 'for word in git commit; do break; done'
check ambiguous '' 'git -C "$WORKTREE" commit -m "динамическая цель"'
check ambiguous '' 'git -C "$(pwd)" commit -m "динамическая цель"'
check ambiguous '' 'echo $(git commit -m "скрытый коммит")'
check ambiguous '' 'sh -c "$SCRIPT"'
check ambiguous '' 'git -c alias.save="!git commit" save'
check ambiguous '' 'cd subdir && git commit -m "другая директория"'
check ambiguous '' 'git --git-dir=/tmp/other commit -m "другая база Git"'
check ambiguous '' 'git --work-tree=/tmp/other commit -m "другое дерево"'
check ambiguous '' 'git --git-dir /tmp/other commit -m "другая база Git"'
check ambiguous '' 'git --work-tree /tmp/other commit -m "другое дерево"'
check ambiguous '' 'GIT_INDEX_FILE=/tmp/index git commit -m "другой индекс"'
check ambiguous '' '"$GIT" commit -m "динамическая команда"'
check ambiguous '' 'eval "git commit -m eval"'
check ambiguous '' 'git commit --all -m "изменённый индекс"'
check ambiguous '' 'git commit --only path.txt -m "изменённый индекс"'
check ambiguous '' 'git commit path.txt -m "изменённый индекс"'
check ambiguous '' 'git commit -am "изменённый индекс"'
check ambiguous '' '(cd /tmp && git commit -m "подоболочка")'
check ambiguous '' 'git commit --patch -m "меняет индекс"'
check ambiguous '' 'env -C /tmp git commit -m "другая директория"'
check ambiguous '' 'env -S "git commit"'
check commit "$cwd" '/usr/bin/time git commit -m "префикс"'

echo "мост к общему runner использует изолированный AGENTS_HOME:"
scratch="$(mktemp -d)"
fixture="$(mktemp -d)"
real_agents="$(mktemp -d)"
trap 'rm -rf "$scratch" "$fixture" "$real_agents"' EXIT
mkdir -p "$scratch/hooks"
printf '%s\n' '#!/usr/bin/env python3' 'import os, sys' 'open(os.environ["RUNNER_ARGS"], "w", encoding="utf-8").write("\n".join(sys.argv[1:]))' 'print("{\"status\": \"passed\"}")' > "$scratch/hooks/gate.py"
chmod +x "$scratch/hooks/gate.py"
if ! RUNNER_ARGS="$scratch/args" AGENTS_HOME="$scratch" "$HOOK" <<<'{"session_id":"test-session","tool_input":{"command":"git commit -m test"}}'; then
  echo "  ПЛОХО общий runner не дал пройти проверку" >&2
  failed=1
elif [ "$(paste -sd ' ' "$scratch/args")" = "run --root $cwd --mode staged" ]; then
  echo "  ok   runner получил только staged root"
else
  echo "  ПЛОХО общий runner получил неверные аргументы: $(paste -sd ' ' "$scratch/args")" >&2
  failed=1
fi

echo "настоящий staged-снимок сильнее зелёного working tree:"
git -C "$fixture" init -q
git -C "$fixture" config user.email hook-test@example.invalid
git -C "$fixture" config user.name hook-test
printf '%s\n' 'check:' $'\t@test "$$(cat verdict)" = good' > "$fixture/Makefile"
printf '%s\n' good > "$fixture/verdict"
git -C "$fixture" add Makefile verdict
git -C "$fixture" commit -qm initial
printf '%s\n' bad > "$fixture/verdict"
git -C "$fixture" add verdict
printf '%s\n' good > "$fixture/verdict"
if ! make -C "$fixture" check; then
  echo "  ПЛОХО fixture working tree должен быть зелёным" >&2
  failed=1
fi
cp -R "$HOME/.agents/hooks" "$real_agents/hooks"
printf '%s\n' '{"version":2,"gates":{' "\"$fixture\":{\"kind\":\"git\",\"command\":\"make check\",\"timeout\":30,\"dependencies\":[]}}}" > "$real_agents/gates.json"
if hook_output="$(AGENTS_HOME="$real_agents" AGENTS_STATE_ROOT="$real_agents/state" "$HOOK" 2>&1 <<EOF
{"session_id":"test-session","tool_input":{"command":"git -C $fixture commit -m staged"}}
EOF
)"; then
  echo "  ПЛОХО hook разрешил зелёный working tree при красном staged-снимке" >&2
  failed=1
else
  if [[ "$hook_output" == *'"status": "failed"'* ]]; then
    echo "  ok   hook заблокировал красный staged-снимок"
  else
    echo "  ПЛОХО fixture упал по другой причине: $hook_output" >&2
    failed=1
  fi
fi
git -C "$fixture" add verdict
if AGENTS_HOME="$real_agents" AGENTS_STATE_ROOT="$real_agents/state" "$HOOK" <<EOF
{"tool_input":{"command":"git -C $fixture commit -m staged-good"}}
EOF
then
  echo "  ok   hook принял исправленный staged-снимок"
else
  echo "  ПЛОХО hook не принял исправленный staged-снимок" >&2
  failed=1
fi

if [ "$failed" -ne 0 ]; then
  echo "САМОПРОВЕРКА ПРОВАЛЕНА — распознаватель гейта врёт." >&2
  exit 1
fi
echo "самопроверка пройдена"
