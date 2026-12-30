# Мониторинг с повторной съёмкой и свежестью данных

Adaptive mission поддерживает opt-in `revisit`: последовательность публично
объявленных окон. Для каждого окна требуются **новые native capture chains**
и ACK-доставка до его дедлайна. Исполнитель, орбиты, clock, продукты и ресурсы
сохраняются между окнами. Успех одной заявки больше не завершает всю такую
миссию.

## Конфигурация

Поле находится рядом с `mission`, `candidate_edge_m`, `max_patches` в
adaptive specification:

```json
{
  "windows": [
    {"id": "initial", "release_sec": 0.0, "deadline_sec": 10.0},
    {"id": "refresh", "release_sec": 12.0, "deadline_sec": 32.0,
     "max_age_sec": 20.0}
  ],
  "max_uses_per_candidate": 2,
  "min_capture_gap_sec": 4.0,
  "idle_step_sec": 60.0
}
```

`revisit` содержит 2–8 уникальных неперекрывающихся окон в хронологическом
порядке. Они должны лежать внутри общего mission interval. Расписание —
часть public contract; это не доступ к будущей погоде или скрытым отказам.
Без `revisit` сохраняется прежняя adaptive-постановка. Отсутствующее/null
поле опускается при сериализации, сохраняя прежние v1 case seals/IDs.

GeoMissionSpec теперь допускает deadline до 259 200 с, в пределах объявленного
native scene horizon. Это верхняя граница конфигурации, **не доказательство
выполнимости или квалификация трёхсуточной миссии**. Остаются один camera,
прямая ground delivery, до 64 candidates, до 16 patches и до 512 model calls.
Opt-in [fleet](ADAPTIVE_FLEET.md) расширяет этот workflow до 2–4 объявленных
камер с локальной обработкой и прямой доставкой, сохраняя оконную семантику.
Для большой постановки необходимо согласовать эти бюджеты самостоятельно.

## Семантика возраста

Для окна \([r_w,d_w]\) с максимальным возрастом \(a_w\) вводится граница:

\[
b_w=\max(r_w,d_w-a_w).
\]

Без `max_age_sec` используется \(b_w=r_w\). Новую заявку нельзя создать
ранее \(b_w\); её native `release_sec` равен текущему времени, а native
`deadline_sec` равен \(d_w\). Исполнитель тем самым не может начать acquisition
раньше допустимой границы. Возраст всей acquisition conservatively ограничен
**на момент дедлайна окна**, а не только на момент ранней доставки.

Это намеренно более строгий контракт, чем «свежо при получении». Контроллер
не вычисляет для каждого пикселя отдельный rolling age и не переносит старое
покрытие в новое окно. Каждая patch получает `window_id` и собственные
request/raw/final/job IDs. Parent union включает только patches своего окна;
при quality-критерии оценивается usable ACK union, иначе geometric ACK union.
Порог исходной AOI не заменяется суммой долей отдельных снимков.

## Повторное использование цели

Candidate можно использовать один раз внутри окна и повторять в других
окнах до `max_uses_per_candidate`. Геометрия цели остаётся прежней.
Новый request/product не является переименованной копией старого результата.

`min_capture_gap_sec` — пауза **после наблюдаемого завершения предыдущей
acquisition этого candidate до выпуска следующей заявки**. Время завершения
берётся из public source evidence. Это не start-to-start interval и не
глобальный duty-cycle камеры. Pending попытка без materialized capture
не разрешает повтор. Потребление энергии, CPU, radio и ограничения payload
по-прежнему исполняются native-моделью.

Используется прежний heuristic score по пересечению candidate cell с текущим
остатком; actual footprint определяется только native acquisition. Метод
не является прогнозным планировщиком и не гарантирует оптимального выбора
камеры, окна или орбитального прохода.

## Ожидание и точные границы

Idle coasting может использовать шаг до `idle_step_sec` (максимум 3600 с),
только если нет accepted/running commands и незавершённых native requests.
Эффективный максимум равен `max(mission.decision_sec, idle_step_sec)`:
обычный decision step этим параметром не уменьшается.
При pending acquisition/processing/delivery, включая settling после slew,
сохраняется обычный mission decision step.

Advance обрезается на ближайшей release/freshness/deadline границе; public
cooldown также ограничивает policy idle step. Время реально передаётся в
`MissionRuntime.advance`: не меняются исходные орбиты, не восстанавливается
батарея, не телепортируется аппарат и не создаётся продукт пропущенной съёмки.
Слишком длинный idle при pending requests отклоняется без изменения runtime.
Этот механизм не является adaptive numerical timestep орбитального solver.

## Фиксация результатов и reward

Когда все parents окна достигли порога ACK-покрытия, сохраняется immutable
публичный snapshot с `window_id`, `settled_sec`, parents и `success`. При
достижении deadline окно фиксируется неуспешным, если порог не достигнут.
Поздняя доставка не переписывает результат старого окна. Провал любого окна
завершает строгую постановку «выполнить все окна»; иначе контроллер переходит
к следующему. Конечный успех требует всех окон.

Fork охватывает создание заявки, native execution/advance, settlement и
построение post-settlement projection. Ошибка после фиксации в candidate fork
не оставляет изменений ни в resource executor, ни в журнале окон. Ledger
входит в native witness и восстанавливается через replay, а не принимается
на веру из загруженного JSON.

Reward явно включён в public contract: +1 за успешное окно, −1 за каждое
незакрытое окно при terminal failure, суммарный time cost не более 0,01 за
полную mission duration. Нормализация не делает долгую успешную миссию хуже
раннего провала только из-за секунд ожидания. Call-budget truncation остаётся
неуспехом с возможным partial-progress reward и экспортируется в RL;
для SFT одного частичного результата недостаточно.

## API, оператор и данные

Используются существующие geographic endpoint и `request_gap` action.
Выбор active window определяется контроллером; агент не может выпустить
заявку будущего окна досрочно или подменить `window_id` в action.

Public `revisit` observation содержит schedule, active window, total windows
и settled ledger. Proposal включает `window_id`, deadline, capture cutoff
и ближайший known cooldown. Workbench показывает панель «Окна мониторинга».
Карта отображает покрытие текущего окна; прошлые результаты остаются в ledger.
Report/timeline и compact/full SFT/RL сохраняют эту причинную связь.
Даже в reference-only compact fallback есть отдельный descriptor `revisit`;
доступ к нему идёт через прежний bounded public read tool. Лимиты чтения
сохраняются и не гарантируют загрузку всей геометрии ledger за один ответ.

`verify_episode` и `verify_mission` повторяют native execution и settlement,
включая disk round-trip. Пересчёт внешнего SHA не позволяет добавить фиктивное
успешное окно. Полная history находится в audit record, а не передаётся
модели как конфигурация/truth. Baseline — `scripted_public`; inference или
обучение LLM в проверках не выполняется.

## Локальные проверки

```bash
python -m pytest tests/test_revisit.py -q
python -m examples.modeling.revisit_study \
  --profiles monitoring stale tight-age --output artifacts/my-revisit
python -m examples.modeling.revisit_study \
  --profiles idle-gap --output artifacts/my-idle-revisit

# Локальный сервер, Chromium и Playwright:
python -m examples.modeling.usable_coverage_ui --revisit \
  --base-url http://127.0.0.1:8904 --output artifacts/my-revisit-ui
```

Constructed optical controls:

- Monitoring: два окна, тот же candidate, разные продукты; первое ACK на 7 с,
  второе на 25 с. Орбиты/hardware не перестраивались ради успеха.
- Stale: разрешена только одна patch; первое окно выполнено, второе не получает
  credit за старую доставку и завершается неуспешно на 32 с.
- Tight-age: новое окно допускает acquisition только с 30 с при дедлайне 32 с;
  полный capture/process/delivery не помещается, второе окно неуспешно.
- Idle-gap: горизонт 300 с и второе окно с 280 с. Реальное native coasting
  шагами до 60 с сохраняет историю первого окна; исход второго определяется
  изменившейся геометрией и native constraints, без гарантии успеха.

Это не multi-orbit benchmark и не flight calibration. В частности, краткие
контроли не доказывают fidelity длительного thermal/orbit/weather прогноза.
Следующий этап — реальные повторные орбитальные проходы, разные даты/AOI,
независимые сравнения access/pointing, ограничения стоимости и приоритетов,
bounded rolling freshness и распределённое владение результатами.

Итоговые свидетельства: `artifacts/revisit-20261124/final`, сводная печать
[`acceptance/TEMPORAL_REVISIT_V1.json`](acceptance/TEMPORAL_REVISIT_V1.json).
Предварительные прогоны в `before-ledger-reference` относятся к коду до
добавления descriptor для минимального контекста. Полный регрессионный набор
181 tests прошёл на этой редакции; после изолированного изменения compact
fallback финальная выборка 105 tests повторила новые revisit/compact,
quality и geographic/API проверки. Хеши остальных 414 Python-модулей совпали.
25 из этих проверок — новые temporal tests. CI не добавлялся.
