# Исходники конфигурации

- `client-profile.json` — канон ролей Kimi Code; `generate-clients` создаёт адаптеры `agents/kimi/`.
- `kimi/` — переносимые настройки Kimi Code (`SYSTEM.md`, `config.toml` без секретов); установка и проверка — `bin/sync-kimi-config`.
- `harness-publish.exclude` — пути корп-оверлея, исключаемые из публичного ядра.

Нативная проверка загрузки клиента — [unified-setup](/Users/matvey/.agents/docs/clients/AGENTS.md).
