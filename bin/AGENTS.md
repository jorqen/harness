# Общие команды

| Команда | Когда использовать |
|---|---|
| `workspace-map show --cwd PATH` | Свежий индекс любой папки и цепочка её правил |
| `workspace-map audit --cwd PATH` | Полный обход дерева и пропущенные инструкции на границах |
| `project-skills catalog/resolve` | Найти и прочитать навык выбранного проекта |
| `project-launch list/run` | Узнать и запустить локальный сервис из `.agents/launch.json` |
| `generate-clients --check` | Проверить производные карточки ролей Kimi; `--write` обновляет их |
| `sync-kimi-config --check` | Проверить настройки Kimi (`SYSTEM.md`, `config.toml`) против `config/kimi/`; `--write` устанавливает их, сохраняя провайдеров и OAuth целевой машины |
| `browser-session` | Поддержка навыка [browser-session](/Users/matvey/.agents/skills/browser-session/SKILL.md) |
| `check-kustomizations` | Структурная проверка Kubernetes/Flux конфигурации |
| `tg` | Пользовательский Telegram CLI; [доступ и разрешения](/Users/matvey/.agents/docs/telegram.md) |
| `harness-publish` | Экспорт публичного ядра в GitHub; исключения — `config/harness-publish.exclude` |

Точный интерфейс — `--help` выбранной команды; проверки скриптов — `tests/`.
Корпоративные команды — в оверлее [AGENTS.corp.md](/Users/matvey/.agents/AGENTS.corp.md).
