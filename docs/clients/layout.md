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
