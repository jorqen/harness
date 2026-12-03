# Jev и выбор навыков

Проверено 27.10.2026: автоматический `jev-skill-suggestion` не устанавливается вместо
штатного scoped-каталога. Решение основано на текущем коде и изолированной проверке,
а не на обещании «почти бесконечных токенов».

Проверен [source 4efb68547887d2a4dd714074bd7ecb4171dc9fee](https://github.com/davila7/claude-code-templates/tree/4efb68547887d2a4dd714074bd7ecb4171dc9fee/cli-tool/components/mods/productivity/jev-skill-suggestion),
MIT; последнее изменение пакета — [55457cf](https://github.com/davila7/claude-code-templates/commit/55457cfcc76eebeb9f8ad7018573be1f89c1fef0).
Сравнение с прежним проверенным snapshot d5bded9 показало в hook только изменения
комментариев. Это сторонний hook-протокол другого клиента; Kimi Code его не исполняет.

## Поведение проверенной версии

Шесть offline fixtures вызвали настоящий `register`/`decide` с подставленным
классификатором, без моделей, ключей и изменения настроек клиентов:

| Сценарий | Наблюдение |
|---|---|
| Classifier недоступен | Default уже скрыл каталог, а подсказки нет. «Fail-open» не возвращает discovery модели. |
| Compaction и изменённый SKILL.md | Следующий prompt получает сохранённое старое тело: очищается `injected`, но не `files`. |
| Winner имеет fit 0,1, другой кандидат 0,95 | Winner принимается: порог проверяется по максимуму всех fit. |
| Команда отсутствует в native listing | Default content mode всё равно инжектирует её из `command.list()`. |
| `disable-model-invocation: true` | Автоматическая инъекция заблокирована — этот отдельный guard работает. |
| `inject=suggest`, каталог оставлен видимым, classifier упал | Native discovery сохраняется; преимущество скрытия каталога при этом исчезает. |

Механика — [hook](https://github.com/davila7/claude-code-templates/blob/4efb68547887d2a4dd714074bd7ecb4171dc9fee/cli-tool/components/mods/productivity/jev-skill-suggestion/hooks/jev-skill-suggestion.ts)
и [selection policy](https://github.com/davila7/claude-code-templates/blob/4efb68547887d2a4dd714074bd7ecb4171dc9fee/cli-tool/components/mods/productivity/jev-skill-suggestion/hooks/policy.ts).
Fixtures проверяют поведение этих функций; они не являются native acceptance Kimi
и не измеряют качество настоящего Jev. Точные scoped ID/digest нашего
[loader](../../skills/project-skills/SKILL.md) этот mod не использует.

## Стоимость и допустимое применение

Default без ключа вызывает встроенный classifier клиента один раз на prompt;
с TypeSafe/Gateway — до двух запросов, с prompt, описаниями всех кандидатов и
выдержками shortlisted навыков. Это перенос входа в другой вызов, а не доказанная
экономия всей работы. Нативный `/setup` дополнительно меняет skill visibility;
installer с плавающей main не закрепляет код одним pin npm-пакета.

[Модели](https://docs.typesafe.ai/models) на дату проверки: Jev 1.14, $0,042 за миллион
входных токенов, output бесплатен; default окно 64k на запрос / 32k на вопрос.
Это цена отдельного API, а не пересчёт лимита текущего клиента. Низкая цена не
устраняет ошибки маршрутизации. [Доступ](https://docs.typesafe.ai/introduction/quickstart)
и [privacy](https://typesafe.ai/legal/privacy-policy) проверяются до использования.
MIT обвязки не предоставляет credentials/оплату, лицензию весов или универсальную
zero-retention гарантию. Confidence не доказывает правильность ответа.

Возвращаться к Jev имеет смысл для отдельной массовой классификации конечного набора
несекретных вариантов. Пилот должен сравнить качество, abstain/error, latency и полную
стоимость на одинаковых задачах; сбой обязан сохранить native путь. Исправление
перечисленных случаев и совместимость с нашим discovery — критерий пересмотра mod.
Проценты подписки и экономия русскоязычного контекста пока не измерены.

Смежные обвязки оцениваются по [адаптерам](jev-adapters.md).
