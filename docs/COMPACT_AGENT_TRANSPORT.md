# Компактные наблюдения и чтение публичных деталей

Профиль `compact/1` отделяет объём сообщений LLM от подробности исполнения
миссии. Поддерживаются `native_campaign` (включая geographic/mosaic) и
`adaptive_coverage`. Физический executor, исходные AOI, продукты, ACK,
ресурсные ограничения и критерии успеха сохраняются. Режим включается явно;
без `transport` используется прежний полный формат.

## Что получает агент

`space-env.compact-observation/1` содержит revision, SHA256 полного текущего
публичного наблюдения, ограниченный summary и ссылки на опущенные детали.
Длинные строки и геометрия заменяются дескрипторами; сокращённые списки и
словари обозначаются `pages` с `total`, `shown`, `partial`. При особенно
большом summary остаются ссылки на именованные разделы. Отсутствие элемента
в префиксе не означает его отсутствия в среде.

Каталог упорядочен enabled-first для текстового агента. Действия выбираются
по ID; порядок не является индексом native vector mask. Повторяющийся
`planning_input`, `native.action_mask`, `relations`, `feature_names` и
`binding` исключаются из этого транспорта, включая чтение деталей.
Структурированный planning dump не предоставляется через этот read tool.

Настройки по умолчанию:

- Наблюдение: максимум 16 384 байт canonical JSON UTF8.
- Tool response: максимум 24 576 байт, включая штраф завершения по бюджету.
- Аргументы: максимум 4096 байт UTF8; ID вызова — до 128 символов.
- Детали: до 8 попыток чтения, до 65 536 суммарных UTF8-байт содержимого.
- Один read response: до 8192 байт; фрагмент — до 2048 Unicode codepoints.
- Все вызовы, включая ошибки и чтения, расходуют общий `max_calls` эпизода.

Это **байтовые**, а не токеновые лимиты. JSON tool schema, инструкция,
публичное задание и HTTP-конверт находятся вне лимита observation. Вся
история накапливается; отдельный лимит размера сообщения не гарантирует
помещение полного эпизода в контекст конкретной модели. Настройки проходят
strict validation; нельзя задавать произвольный размер или тип профиля.

## Read tool

Имя: `space_env_public_read`. Аргументы:

```json
{
  "expected_revision": 0,
  "reference_id": "public-<выданный средой идентификатор>",
  "offset": 0,
  "max_chars": 1024
}
```

Ссылка действительна только для текущего полного публичного наблюдения и
его revision. Запросы с устаревшим revision, неизвестной ссылкой, неверным
offset, лишними полями или исчерпанным бюджетом отклоняются. Произвольных
JSON pointers, файловых путей и сетевых URL нет. Ссылки выдаются исключительно
на уже опубликованные данные; конфигурация, будущие события и trainer truth
не являются источниками read tool.

Ответ содержит `content`, `offset`, `next_offset`, `total_chars`, `has_more`
и SHA256 **полного** значения. Это фрагмент canonical JSON, который может
заканчиваться внутри числа или строки. Нужно последовательно склеить
`content`, проверить SHA256 UTF8-байт склеенной строки, затем выполнить JSON
parse. SHA совпадает с native `digest` исходного значения. Не следует
проверять его через JavaScript parse/stringify: это меняет числовые токены
вроде `1.0` и нарушает печать. Offset считается
в Unicode codepoints; расход содержимого — в UTF8-байтах. Служебный overhead
учитывается в отдельном лимите размера ответа. Для штрафа последнего вызова
зарезервирован запас в конверте.

Чтение не меняет native checkpoint, revision и время миссии. Успешный read
имеет нулевые reward/elapsed; ошибочный — reward −0,1 без продвижения времени.
Последний вызов также может получить объявленный штраф незавершённой задачи.
Неудачные read attempts расходуют read-call budget. `read_budget` сообщает
остатки. При недостаточном бюджете восстановление большой геометрии целиком
не гарантируется. Геометрия передаётся точно в исходной опубликованной CRS:
LAEA-метры не переинтерпретируются как долгота/широта.

## Python и API

```python
from space_env.industrial.workbench import MissionWorkbench

w = MissionWorkbench({"profile": "detour"}, transport={})
model_context = w.agent_view()   # compact observation, обе tool schemas, задание
operator_view = w.observe()     # полное публичное состояние и география

# Для geographic case:
# w = MissionWorkbench.from_geographic_case(case, transport={})
# Для отдельного episode: IndustrialEpisode(session, transport={...})
```

В `IndustrialEpisode.call(..., name="space_env_public_read")` используется
тот же механизм записи tool messages, что и для действий. LLM-клиент должен
зарегистрировать **обе** схемы: `tool_schema()` и `read_tool_schema()`.
Автоматическая миграция всех существующих LLM runners не выполняется.

Создание Workbench через POST `/api/mission-workflows` принимает optional
`transport` рядом с `creation_key` и `specification`; `/geographic` — рядом
с `case` либо `inputs`:

```json
{"creation_key":"compact-demo","specification":{"profile":"detour"},"transport":{}}
```

После создания:

- GET `/api/mission-workflows/{id}/agent`: model context без полной карты.
- POST `.../{id}/agent-step`: `{call_id, arguments}`; возвращает компактный transition.
- POST `.../{id}/public-read`: тот же конверт, arguments — схема read tool.
- GET `.../{id}` и POST `.../{id}/baseline-step`: полный **операторский** интерфейс.
- GET `.../{id}/episode` и `.../{id}/training`: audit/training только после завершения.

Model-facing POST ответы намеренно не оборачиваются полным operator view.
HTTP-оболочка и tool response имеют разные границы размера. Повтор одного
`call_id` с тем же телом и именем tool возвращает кэшированный ответ без
повторного расхода бюджета; изменение тела/имени отклоняется. API manual
calls имеют provenance `human`; смешивание с baseline в одном эпизоде
запрещено. Python adapter может явно использовать `external_llm`; это само
по себе не attestation inference. Локальный Workbench не является защищённым
многопользовательским сервисом; agent routes не заменяют авторизацию.

В UI `/mission-workflows` перед созданием включите «Компактные наблюдения
для LLM». Карта, доступные действия и телеметрия остаются полными. Раздел
«Что получает LLM-агент» показывает фактический компактный transport.
Baseline намеренно видит полные текущие публичные данные: запуск baseline
не оценивает способность LLM принимать решения по сокращённому контексту.

## Replay, данные и аудит

Compact record сохраняет параметры транспорта, `read_usage` и полный
`public_trace`: начальное публичное наблюдение и наблюдения после native
действий с соответствующими event indices. Read calls не дублируют состояния
в этой trace. Нативный feedback хранится вместе с полным состоянием; модель
получает ограниченную проекцию feedback и хеш исходного публичного ответа.
Поэтому audit record может стать **больше**, несмотря на меньшие сообщения.

`verify_episode` восстанавливает executor, заново выполняет все read/step
calls и сравнивает ответы, сообщения, trace, budgets, метрики и final
checkpoint. Пересчитанная внешняя печать не позволяет подменить trace или
usage. `save_mission`/`verify_mission` используют полный public trace для
операторского timeline; сокращённые координаты не становятся ground truth.

Verified RL/SFT rows содержат фактические компактные messages и transport
metadata. Ни `public_trace`, ни checkpoint/configuration не копируются в
сообщения. RL сохраняет неуспехи и ошибки; SFT требует успешного эпизода без
ошибок. Уведомления об источниках геоданных сохраняются прежним способом.

## Воспроизводимая локальная проверка

```bash
python -m pytest tests/test_compact_transport.py -q
python -m examples.modeling.compact_transport_study --output artifacts/my-compact-study
# При запущенном локальном сервере, Playwright и Chromium:
python -m examples.modeling.geographic_workbench_ui --compact \
  --base-url http://127.0.0.1:8899 --output artifacts/my-compact-ui
```

Свидетельства от 23 ноября 2026: `artifacts/compact-transport-20261123`.
Сводная печать исходников, артефактов и результатов:
[`acceptance/COMPACT_AGENT_TRANSPORT_V1.json`](acceptance/COMPACT_AGENT_TRANSPORT_V1.json).
Парная синтетическая geographic миссия: 6 одинаковых физических действий,
конечные checkpoint, метрики и operator timeline совпали. В compact arm
добавлено одно чтение. Размер canonical JSON сообщений: **142 289 → 74 888
байт (−47,37%)**; максимум compact observation — 9318 байт, response — 9571.
Оба bundle прошли native replay и экспорт SFT/RL. Это небольшой успешный
контроль транспорта, не бенчмарк сложности миссий или качества LLM.

25 новых тестов проверяют caps, Unicode/точное восстановление, stale/hash
guards, call budget, replay/подмену trace, отсутствие trace в training,
legacy default, API isolation и adaptive prefix. Проверка wheel 0.134.0:
414 Python modules и 4 UI assets совпадают с исходниками; один read + три
adaptive native шага воспроизведены, RL экспортирован. Prefix завершается
по call budget и не объявляется успешной adaptive миссией.

Регрессионный набор: **92 passed** (industrial agent, Workbench/API,
allocation, geographic, adaptive coverage, public coverage и mosaics).
Отдельная проверка SHA исходных UTF8-фрагментов также прошла. Это локальные
проверки; CI не добавлялся.

Браузерная проверка: реальный импорт, acquisition/ACK слои, панорамирование,
holes, мобильная вёрстка, скачивание episode/training, независимый replay и
точное совпадение строк. Внешних запросов и page errors не было.

## Устойчивость cold replay

Дополнение к cold replay, 23 ноября: выбор полей сокращённого словаря теперь
идёт в каноническом порядке ключей. Иначе JSON save/load мог выбирать другой
набор полей при одинаковом полном публичном состоянии. Добавлен отдельный
regression test на перестановку словарей. Предыдущие результаты выше —
исторический контроль; актуальный повтор в
`artifacts/usable-coverage-20261123/final/transport-parity` дал
**143 066 → 74 616 байт (−47,85%)**, с равными checkpoint, метриками и timeline.
Quality/adaptive/mosaic bundles дополнительно проходят чтение с диска и
повторную native verification. Токеновые и learned-policy выводы не делаются.

## Следующий блок

Нужны tokenizer-aware context budgets для конкретных моделей, отдельная
политика выбора прочитываемых деталей и оценка learned planners при одинаковых
information budgets. По моделированию: quality-aware usable coverage,
длительные revisit-сценарии и distributed raw fusion. Этот transport не
расширяет физическую точность, не выполняет inference/training и не доказывает
превосходства над другими симуляторами.
