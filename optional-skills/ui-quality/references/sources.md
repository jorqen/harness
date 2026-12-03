# Источники и границы заимствований

Проверено 27.10.2026. Этот пакет — локальная процедура Matvey, написанная заново;
исходные пакеты, их CLI, hooks, код, изображения и стили здесь не поставляются.
Источники помогают выбрать приём, а требования проекта определяют результат.

| Источник | Что использовано | Что не следует из источника |
|---|---|---|
| [Google: AI UI design](https://aistudio.google.com/learn/ai-ui-design-google-ai-studio), Geneviève Huskens, 16.09.2026 | Направление по референсу, реальная типографика, сравнение вариантов, точечная правка и удаление лишнего. | Для нашего workflow не нужны AI Studio, платный Nano Banana API или повторная генерация всего приложения. |
| [Impeccable skill](https://github.com/pbakaus/impeccable/blob/d34c87e1a00989ae8dbdd7f6b30b70f23319e860/skill/SKILL.src.md), [operate](https://github.com/pbakaus/impeccable/blob/d34c87e1a00989ae8dbdd7f6b30b70f23319e860/skill/reference/operate.md), [polish](https://github.com/pbakaus/impeccable/blob/d34c87e1a00989ae8dbdd7f6b30b70f23319e860/skill/reference/polish.md); Apache-2.0 | Различие назначения поверхности, уточнение до оформления, сохранение сценария при полировке и проверка рендера. | Его installer, binary, обязательный context/craft-floor, отдельные PRODUCT.md и critique-storage не являются частью этого пакета. Числа длительностей и всеобщие checklist не переносятся. |
| [GOV.UK error summary](https://design-system.service.gov.uk/components/error-summary/) | Связать ошибку с конкретным полем/действием и проверить доступный путь исправления. | Государственный бренд, конкретная композиция каждой формы и его frontend-пакет не предписываются остальным продуктам. |
| [Carbon empty states](https://www.carbondesignsystem.com/building-blocks/core/patterns/empty-states), обновлено 11.08.2026 | Состояние без данных объясняет причину и допустимый следующий шаг; первый запуск и сбой требуют разных сообщений. | Не каждый экран нуждается в иллюстрации, CTA или расширенном onboarding. |
| [WAI APG modal dialog](https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/) | Контроль фокуса, доступное название и возврат после закрытия модального диалога. | ARIA-атрибуты без реального взаимодействия не доказывают доступность. |

[Refero](https://styles.refero.design/) и [Component Gallery](https://component.gallery/)
используются для поиска примера. Refero прямо отмечает интерпретацию ролей и
реконструированный HTML: его DESIGN.md не является официальным исходником бренда.
Галерея компонентов ведёт к первичной системе; лицензию конкретного материала
проверяй там перед переносом. Пример [Vercel в Refero](https://styles.refero.design/style/f24daf3a-d43f-4dec-85a9-8ac1d5148a03)
прочитан как референс, его код и значения не скопированы.

Лицензия репозитория не выдаёт автоматически права на все названия, шрифты,
изображения и фирменные материалы. При фактическом заимствовании кода или текста
сохраняй необходимые notices и условия именно выбранного источника.
