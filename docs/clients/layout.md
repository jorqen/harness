# Раскладка

Единственный клиент — Kimi Code. Он нативно читает `~/.agents/AGENTS.md`, `AGENTS.md`
active worktree, навыки `~/.agents/skills/` и `.agents/skills` active worktree; внешние
company/optional выдаёт общий loader. `hooks/hooks.json` подключается только собственным
механизмом клиента при наличии отдельной конфигурации. `rules/`, `docs/` и `bin/` доступны
по абсолютному пути, `gates.json` — общий runner проверок.

Карточки ролей наследуют нативную модель/effort/session policy; явный override задаётся
только для отдельной потребности. Роли подключают общий текст из `agents/explorer.md`,
`agents/worker.md` и `agents/architect.md`, а reviewer — общий
[протокол ревью](/Users/matvey/.agents/rules/quality/review/AGENTS.md). Инструменты и явные
overrides остаются особенностью карточек клиента. Локальная роль с тем же именем может
затенить глобальную: новые роли добавляются только для отдельной проектной функции.

`generate-clients` создаёт из `config/client-profile.json` карточки `agents/kimi`;
других managed client packages генератор не создаёт. Старые клиентские bridges
(`CLAUDE.md`, `.claude/`) в проектах отклоняются структурными проверками как
неподдерживаемые.

Дополнительные pet-скиллы подключаются по `skill-scopes.json`; их устройство и обновление —
[дополнительные навыки](/Users/matvey/.agents/docs/pet-project-skills.md). Они не становятся
глобальными для компаний.

## Бюджет стартового контекста (≤ 10 000 токенов)

Решение от 12.12.2026: статический вход новой сессии держится ниже 10 000 токенов.
В `~/.kimi-code/SYSTEM.md` задан компактный системный промпт (~100 слов; вместе с
глобальным и корневым `AGENTS.md` ~260 слов; без `${cwd_listing}`, `${base_prompt}` и
`${skills}`) только с `${agents_md}`. Каталог навыков в стартовый промпт не входит:
агент находит навыки по `~/.agents/skills/AGENTS.md` и `.agents/skills/` и читает нужный
`SKILL.md`. `SYSTEM.md` читается при старте процесса приложения.
В `~/.kimi-code/config.toml` заданы `builtin_product_skills = false`,
`read_media_merged = true` (медиа читаются через `Read`), включены `NotifyUser` и
`WaitFor`, а `[tools].disabled` содержит только неиспользуемые за 45 дней инструменты
(`AgentSwarm`, `CreateGoal`, `GetGoal`, `SetGoalBudget`, `UpdateGoal`, `CronCreate`,
`CronDelete`, `CronList`). Остальные встроенные инструменты (`Read`, `Edit`, `Write`,
`Grep`, `Glob`, `Bash`, `TodoList`, `AskUserQuestion`, `ExitPlanMode`, `Skill`,
`WebSearch`, `FetchURL`, `NotifyUser`, `WaitFor`, `Agent`, `Task*`) включены: ленивая
подгрузка `select_tools` поддерживается только для MCP. В настройках
Desktop → Browser отключено `browserAgentControl` (`ui-state.json`): это убирает
напоминание о встроенном браузере (~780 токенов) и его MCP-схему; веб-задачи идут через
`browser-session` или Computer Use.
Ссылки в индексах — относительные от каталога индекса. Канон настроек Kimi хранится в
`config/kimi/` и переносится на другую машину через `bin/sync-kimi-config`; общий
порядок переноса, включая другие AGENTS.md-совместимые агенты, — в [deployment.md](deployment.md).
Замер — по [context-cost.md](/Users/matvey/.agents/docs/context-cost.md).
