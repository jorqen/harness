# Multi-Agent Harness

**Multi-agent development harness** for AI-first coding with Kimi Code and compatible agent clients. Public core of a personal agent workspace: scoped skills, role-based subagents, lifecycle hooks, verification gates, independent read-only reviewers and isolated browser sessions.

This is not a prompt collection but an engineering system: roles, procedures, lifecycle hooks, verification gates and isolated access to browsers and services.

## Key capabilities

- **Scoped skills** — skills (`skills/`) are selected per task, and project skills attach by scope of application (`skill-scopes.json`) via the validator and switcher `bin/project-skills`.
- **Role-based agents** — role profiles (`agents/`): `explorer` and `architect` only investigate code and propose plans, `worker` performs one bounded edit; client role wrappers live in `agents/kimi/`.
- **Lifecycle hooks and gates** — hooks (`hooks/`) check session context, configuration, project health and rules before and after tool calls (`pre-tool.sh`, `post-edit.sh`, `gate.py`).
- **Independent read-only reviewers** — a reviewer starts in a fresh context without the author's dialogue history and follows a read-only contract (never edits or commits), returning confirmed findings to the author before delivery (`rules/quality/review/independent.md`).
- **Isolated browser sessions** — `skills/browser-session/` routes access either through HTTP/API with a session or through an isolated DOM browser with mandatory tab closing, without stealing user focus, keyboard or mouse.

## Architecture and layout

- **Role-based agents** (`agents/`): profiles for independent code review and other specialized roles with restricted tool sets.
- **Scoped skills** (`skills/`, `skill-scopes.json`): TDD, systematic debugging, clean code (`ub-mode`), primary-source research, domain modeling, independent verification (`verify-change`), safe browser sessions (`browser-session`).
- **Development and quality rules** (`rules/`): indexes by language and process; independent change review (`rules/quality/review/`), testing policy, context and token economy (`rules/context/`).
- **Lifecycle hooks** (`hooks/`): checks before and after agent actions, including post-edit checks and format control.
- **CLI and automation** (`bin/`): skill validator/switcher `project-skills`, environment launcher `project-launch`, client config sync and automation tests (`bin/tests/`).
- **Docs and client settings** (`docs/`, `config/`): client application configuration, model and behaviour profiles, integration guides.

## Stack

Python (scripts and hook checks) · Bash (lifecycle hooks) · JSON (config manifests and schemas) · Kimi Code (agent client and native subagents) · MCP (external tools and browser services) · Git (gates and worktree isolation).

## Architectural principles

1. **One fact — one canonical source.** Documentation indexes the source instead of duplicating it; legacy is removed immediately.
2. **Verification beats confidence.** Code changes pass tests, static checks and an independent reviewer agent.
3. **Browser session isolation.** Browser automation runs in a separate isolated DOM context with mandatory tab closing — never hijacking a human's focus, keyboard or mouse.
4. **Role specialization.** Code exploration, architecture, edits and review are separated by role and permissions so an independent reviewer does not rubber-stamp its own author's mistakes.

## Quick start and navigation

The repository mirrors the layout of the `~/.agents/` directory (instructions use paths relative to this root). Agent entry point: [AGENTS.md](AGENTS.md). Section indexes: [rules](rules/AGENTS.md), [skills](skills/AGENTS.md), [commands](bin/AGENTS.md), [hooks](hooks/AGENTS.md), [docs](docs/AGENTS.md).

---

<details>
<summary><b>Русская версия</b></summary>

# Multi-Agent Harness

**Мультиагентный harness разработки** для AI-first кодинга с Kimi Code и совместимыми агентными клиентами. Публичное ядро персонального агентного окружения: навыки по областям, ролевые субагенты, хуки жизненного цикла, гейты проверки, независимые read-only ревьюеры и изолированные сессии браузера.

Это не набор промптов, а инженерная система: роли, процедуры, хуки жизненного цикла, гейты проверок и изоляция доступа к браузеру и сервисам.

## Возможности

- **Навыки по областям (Scoped skills)** — навыки (`skills/`) выбираются по задаче, а проектные навыки подключаются по области применения (`skill-scopes.json`) через валидатор и переключатель `bin/project-skills`.
- **Ролевые агенты (Role-based agents)** — профили ролей (`agents/`): `explorer` и `architect` только исследуют код и предлагают план, `worker` выполняет одну ограниченную правку; клиентские обёртки ролей лежат в `agents/kimi/`.
- **Хуки жизненного цикла и гейты** — хуки (`hooks/`) проверяют контекст сессии, конфигурацию, здоровье проекта и правила до и после вызова инструментов (`pre-tool.sh`, `post-edit.sh`, `gate.py`).
- **Независимые read-only ревьюеры** — ревьюер запускается свежим агентом без истории диалога автора и работает по контракту read-only (не меняет файлы и не коммитит), возвращая подтверждённые находки автору для доработки (`rules/quality/review/independent.md`).
- **Изолированные браузерные сессии** — навык `skills/browser-session/` маршрутизирует доступ либо через HTTP/API с сессией, либо через изолированный DOM browser с обязательным закрытием вкладки, без перехвата фокуса, клавиатуры и мыши пользователя.

## Архитектура и структура

- **Ролевые агенты** (`agents/`): профили для независимого ревью кода и других специализированных ролей с ограниченным инструментарием.
- **Навыки с областями применения** (`skills/`, `skill-scopes.json`): TDD, систематическая отладка, чистый код (ub-mode), ресёрч по первоисточникам, моделирование домена, проведение независимых проверок (`verify-change`), безопасная работа с браузером (`browser-session`).
- **Правила разработки и качества** (`rules/`): индексы правил по языкам и процессам; независимое ревью изменений (`rules/quality/review/`), политика тестирования, работа с контекстом и экономией токенов (`rules/context/`).
- **Хуки жизненного цикла** (`hooks/`): проверки до и после действий агента, включая post-edit проверки и контроль формата.
- **Команды и автоматика** (`bin/`): валидатор и переключатель навыков `project-skills`, сборщик окружения `project-launch`, синхронизация клиентских конфигов и тесты автоматики (`bin/tests/`).
- **Документация и настройки клиентов** (`docs/`, `config/`): конфигурация клиентских приложений, модельные и поведенческие профили, описание интеграций.

## Стек

Python (скрипты и проверки хуков) · Bash (хуки жизненного цикла) · JSON (манифесты и схемы конфигурации) · Kimi Code (агентный клиент и нативные сабагенты) · MCP (подключение внешних инструментов и браузерных сервисов) · Git (гейты и изоляция рабочих деревьев).

## Архитектурные принципы

1. **Один факт — один канон.** Документация индексирует источник, а не копирует его; легаси удаляется сразу.
2. **Проверки важнее уверенности.** Изменение кода проходит через тесты, статические проверки и независимого reviewer-агента.
3. **Изоляция браузерных сессий.** Автоматизация браузера выполняется в отдельном изолированном DOM-контексте с обязательным закрытием вкладки — без перехвата фокуса, клавиатуры и мыши человека.
4. **Ролевая специализация агентов.** Разведка кода, архитектура, правки и ревью разделены по ролям и правам доступа, чтобы независимый ревьюер не подтверждал собственные ошибки автора.

## Быстрый старт и навигация

Репозиторий соответствует размещению оснастки в каталоге `~/.agents/` (в инструкциях используются пути этого корня). Точка входа для агента — [AGENTS.md](AGENTS.md). Индексы разделов: [правила](rules/AGENTS.md), [навыки](skills/AGENTS.md), [команды](bin/AGENTS.md), [хуки](hooks/AGENTS.md), [документация](docs/AGENTS.md).

</details>
