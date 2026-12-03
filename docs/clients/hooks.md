# Хуки

Исходный набор событий — [hooks.json](/Users/matvey/.agents/hooks/hooks.json).
Стартовый hook сообщает пути инструкций и свежий каталог навыков; их тела читаются
по задаче. Он не записывает session state, исходные базы или remembered skills.
SubagentStart предоставляет те же маршруты. Структурный health не задерживает старт.

PreToolUse dispatcher выбирает Git-root из payload и запускает только зарегистрированный
`pre_tool_check` с заданным timeout; вне Git или без него ничего не запускает.
Общий staged-check — `hooks/commit/pre-commit-check.sh`; project wrapper остаётся тонким.
PostToolUse выполняет применимую проверку файла/метаданных. Самостоятельных Git-разрешений
хуки не добавляют. Автоматический Stop-гейт отключён; завершение ответа его не запускает.

Payload содержит cwd, session_id, transcript_path и поля события. Наличие session_id
не означает его сохранения. Пути инструментов абсолютные: PATH приложения минимален.
Доверие hook-конфигурации устанавливается штатно в приложении, trusted_hash не подменяется.

## Зарегистрированные проверки

`gate.py run --root ROOT` выполняет полный зарегистрированный профиль; несколько
`--root` проверяют несколько областей, `--addon NAME` добавляет именованную проверку.
`--mode working|staged|head` выбирает проверяемое представление. Working проверяется
на месте, staged/head — во временной Git-копии с удалением после прогона.
Команды, prepare и timeout живут только в [gates.json](/Users/matvey/.agents/gates.json).

Сохранённых scope, baseline, retry-status, proof, packet и квитанций нет. Новый запуск
выполняет проверку заново. Для reviewer достаточно актуального diff, сведений о чужих
правках и результатов в текущей задаче; [процедура](/Users/matvey/.agents/skills/verify-change/SKILL.md).

`health.py check` проверяет структуру, ссылки и подключения по текущему диску без кэша.
Он не выполняет продуктовые тесты и не доказывает нативную загрузку приложения.
Проверка native-механизма — [контроль в приложении](/Users/matvey/.agents/docs/clients/validation.md).
