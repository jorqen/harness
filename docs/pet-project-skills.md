# Подключение дополнительных навыков

Читать при изменении доступности или обновлении optional-пакетов.
Области — [skill-scopes.json](/Users/matvey/.agents/skill-scopes.json), происхождение,
закреплённые версии и лицензии — [sources.json](/Users/matvey/.agents/optional-skills/sources.json).
Списки проектов и описания пакетов не дублируются вручную.

Одна физическая копия пакета — `~/.agents/optional-skills/<name>`. Общий loader выдаёт
текущий exact scoped ID для фактического cwd; порядок применения —
[project-skills](/Users/matvey/.agents/skills/project-skills/SKILL.md).
Optional/company-пакет не становится глобальным навыком для всех компаний.
Linked worktree определяется по Git common-dir.

Не создавай bridge, клиентский override или `info/exclude` ради discovery. Каталог,
контекст и resolve читают текущие источники, без сохранения выбранных навыков.
Обновление upstream не автоматическое: сверь закреплённую ревизию, локальные изменения,
лицензии, реальные связанные ресурсы и валидатор. Не меняй installed plugin/cache.

Проверка нативной доступности — [свежая сессия](/Users/matvey/.agents/docs/clients/validation.md).
Длина описаний и структурный PASS не доказывают экономии токенов, качества исследования
или конверсии продукта. Решения по другим инструментам —
[интеграции](/Users/matvey/.agents/docs/integrations/AGENTS.md).
