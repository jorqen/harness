# GitHub Projects: изменение вариантов поля

Читать только при изменении конфигурации single-select/multi-select поля. Права на
внешнее изменение задаёт задача; этот документ их не расширяет.

`updateProjectV2Field` с options заменяет переданный список целиком; это не добавление
одного элемента. Сначала прочитай текущие варианты и назначения элементов, сохрани
нужные варианты и их существующие `id`, затем сверь итоговые назначения. Пустой список
по текущей схеме игнорируется.

На 23.09.2026 input single-select и multi-select поддерживает `id`: передавай его для
сохраняемого варианта, чтобы не терять идентичность и значения элементов. Перед
операцией на другом endpoint/version сверь действующую схему.

Текущий контракт: [UpdateProjectV2FieldInput](https://docs.github.com/en/graphql/reference/projects#updateprojectv2fieldinput)
и [ProjectV2SingleSelectFieldOptionInput](https://docs.github.com/en/graphql/reference/projects#projectv2singleselectfieldoptioninput).
