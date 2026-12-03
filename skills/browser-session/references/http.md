# HTTP в текущей сессии

Этот путь не управляет окном Яндекса и подходит для параллельной работы Matvey.
Фоновые запросы всё равно используют аккаунт: изменения данных сайта могут быть
видны в его вкладках, даже когда вкладки и фокус остаются нетронутыми.

Экспортируй только cookies нужных хостов. На этом Mac явно выбирай Яндекс:

```sh
bs_dir=$(mktemp -d)
if ~/.agents/bin/browser-session --browser yandex "$bs_dir/cookies.txt" service.example; then
  curl -sS -b "$bs_dir/cookies.txt" -c "$bs_dir/cookies.txt" \
    --max-time 30 -o "$bs_dir/body" -w '%{http_code}\n' \
    'https://service.example/known-url'
fi
```

При ошибке экспорта не используй пустой, прежний или несуществующий jar. Если инструмент
вернул ID работающего процесса, сначала дождись его окончания; наличие или начальный
фрагмент файла ещё не означает полный ответ. Затем проверь HTTP status и формат тела.

URL и запрос бери из документации сервиса или его штатной формы. Проверь текущего
пользователя через API; UI для этого допустим только по отдельному разрешению.
HTTP 200 и наличие cookies не подтверждают вход.
Для SSO и JS/IndexedDB-сессии cookie jar может быть недостаточен; не переходи
автоматически к [живому браузеру](native-ui.md). На 401 или
anonymous проверь штатное обновление service session через проектный SSO-маршрут
с тем же jar; после возврата снова проверь аккаунт. Не вызывай login/logout повторно
из-за пустого UI или ошибки локального экспорта.

### Bearer-авторизация из localStorage

Если штатный API требует `Authorization: Bearer …`, экспортируй заголовок только для его origin и передавай его через curl-config, не через argv:

```sh
~/.agents/bin/browser-session --browser yandex --bearer-auth \
  "$bs_dir/auth.conf" lkip2.nalog.ru
curl -sS -b "$bs_dir/cookies.txt" --config "$bs_dir/auth.conf" \
  --max-time 30 -o "$bs_dir/body" -w '%{http_code}\n' \
  'https://lkip2.nalog.ru/api/ens/statistics'
```

Reader выбирает профиль по cookie DB и читает только auth-ключи точного origin в LevelDB `.log` и compacted `.ldb`/`.sst`, включая Snappy. Записи разрешаются по sequence; файлы, удалённые при rotation, пропускаются. Срок действия проверяется, отказ выводится без секрета. Для `lkip2.nalog.ru` при истёком токене используется штатный refresh через профиль сервиса, без изменения localStorage; для неизвестных сервисов refresh запрещён. Curl-config создаётся атомарно с правами `0600`, токен не печатается. HTTP 200 по-прежнему проверяет уже API аккаунта, а не сам факт экспорта. Удали auth-config вместе с cookies по завершении.

`--browser` поддерживает `yandex`, `chrome`, `edge`, `brave`, `chromium`, `firefox`.
Для разовой настройки macOS есть `--authorize-keychain`, для проверки без диалога —
`--check-keychain`; порядок и подтверждение — [доступ к Keychain](keychain.md).
Профиль выбирается по свежести cookie DB. `--list HOST` показывает только хосты,
без Keychain и расшифровки; `--sub` добавляет поддомены. `--all` включает истёкшие
cookies и не восстанавливает вход. Точный интерфейс — `browser-session --help`.

Helper читает согласованный SQLite snapshot, включая WAL, и не меняет исходную DB.
На macOS обычный доступ к Safe Storage выполняется с отключёнными диалогами Keychain.
Для Яндекса установленный подписанный helper получает производный ключ через
приватный pipe; если helper отсутствует, сохраняется неинтерактивный локальный reader.
Если доступ недоступен, экспорт возвращает ошибку. Firefox не требует Safe Storage.
Windows Chromium App-Bound Encryption и Safari helper не поддерживает. При отказе
Keychain helper сообщает OSStatus, сохраняет прежний jar и не меняет права доступа.
Это отказ конкретного локального reader, а не признак протухшей сессии. Не открывай
Яндекс и не меняй доступ к Keychain автоматически. Если задача — именно настройка
доступа, используй [разовое системное подтверждение](keychain.md). Иная альтернатива — разовый
[экспорт штатным UI](export.md) после явного разрешения Matvey; сам импорт
уже подготовленного файла не затрагивает окно:

```sh
~/.agents/bin/browser-session --from-export "$bs_dir/export.txt" \
  "$bs_dir/cookies.txt" service.example
```

Поддержаны Netscape и Cookie-Editor JSON. Импорт фильтрует точные хосты и сроки,
не читает Keychain; `--sub` и `--all` имеют тот же смысл. Повреждённый, пустой или
неподдержанный экспорт не заменяет прежний jar. Вывод содержит только хосты и счётчики.

Cookie jar создаётся с правами `0600`. Не выводи секреты; по завершении удали
временные cookies и ответы, сохранив только нужный результат. Запросы изменения
воспроизводи в разрешённом объёме через штатную форму/API и проверяй сохранённый
результат. После таймаута создания сначала проверь, появился ли объект.

Проверки helper:

```sh
/opt/homebrew/bin/python3 -m unittest discover \
  -s /Users/matvey/.agents/bin/tests -p test_browser_session.py -v
```

## Полный GET в общем JSON-формате

С подготовленным jar либо без него для публичного ресурса:

```sh
python3 ~/.agents/skills/browser-session/scripts/http_get.py \
  --url 'https://service.example/known-api' --cookies /private/path/cookies.txt \
  --output /private/path/response.json
```

`--output` сохраняет полный приватный конверт с правами 0600 и выводит короткую
квитанцию. Без него stdout содержит полный конверт. Не подставляй cookie-файл как
выход. Этот GET не открывает браузер, не следует redirects и не меняет jar.
HTTP 401 возвращает 3; транспорт/локальная ошибка — 4. При транспортной ошибке
новый выходной файл не записан; проверь текущий stdout/stderr и код процесса,
прежде чем читать прежний файл. Для JSON/jq и ограниченного ожидания остаётся
[read_json](data.md); его существующий интерфейс и успешная атомарная запись сохранены.

