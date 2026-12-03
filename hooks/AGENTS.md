# Хуки и проверки

- [hooks.json](hooks.json) — зарегистрированные события клиентов.
- [Подключение](/Users/matvey/.agents/docs/clients/hooks.md) — назначение и stateless-контракт.
- `project_context.py`, `context_session.py` — обнаружение текущих инструкций/навыков.
- `gate.py` — однократный запуск зарегистрированных проверок.
- `health.py`, `validate-config.py` — структура, ссылки и конфигурация.
- `commit/` — общий staged-check; `helpers/` — внутренние модули; `tests/` — регрессии.

Запуск — [verify-change](/Users/matvey/.agents/skills/verify-change/SKILL.md).
