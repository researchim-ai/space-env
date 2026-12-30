# C01-B1: фиксированное расписание, две камеры и продолжение эпизода

4 декабря 2026. Расширен [C01-A](TASKING_BENCHMARK_C01.md): появился explicit
scheduled baseline, отчёт о камере каждого продукта и cold continuation
native эпизода. Это первый подэтап C01-B; incoming/cancelled orders и общий
коммерческий workflow не объявляются завершёнными.

## Расписание

`TaskingPolicy.kind="scheduled"` использует `TaskingCase.schedule`:

```json
{
  "id": "case",
  "case": {"...": "sealed geographic mission"},
  "schedule": [
    {"at_sec": 0.0, "action": {
      "choices": {"@central": ["actual-catalogue-action-id"]},
      "advance_sec": 1.0
    }}
  ],
  "resume_after_calls": 3
}
```

Времена конечные, неотрицательные, строго возрастают; максимум 128 entries.
Одновременные команды задаются одним совместным action. Список для scheduled
политики обязателен. План передаётся до запуска и сохраняется в manifest.
Это дополнительный вход фиксированной политики, не результат oracle search.

Политика ждёт ближайший entry с native clock и обычным advance. При наступлении
времени entry исполняется один раз, даже если его команды недоступны. Пропущенное
время не перематывается назад; просроченный entry предлагается на следующей
границе решения. Маски не используются для выбора замены, retry/replanning
не добавлены. Native admissions продолжают действовать; rejected calls и
не достигнутые до завершения эпизода entries видны в result.

Recipe использует известные caller command templates и явно заданные моменты
0/2/4 секунды; при одной камере следующие заказы сдвинуты на 6 секунд.
План не строится прогоном teacher и не меняется по исходам. Это простой контроль,
не оптимальный промышленный планировщик.

## Продолжение native/tool history

```python
from space_env.industrial.agent import resume_episode

prefix = episode.record()  # допускается незавершённый эпизод
continued = resume_episode(prefix)
```

Вход копируется, проверяются source/environment, seal, все tool responses и
полная canonical record parity. Только после этого возвращается восстановленный
IndustrialEpisode. Используется тот же replay engine, что `verify_episode`.
Возвращаются исходные messages, decision IDs, read/decision budgets и native
состояние; новый бюджет не выдаётся. Terminal/budget-exhausted эпизод остаётся
done, а полностью resealed подделка без правильного replay отклоняется.

Это replay prefix от начального состояния, а не физический fast-forward,
не zero-copy resume и не автоматическое сохранение внешнего policy state.
Compact transport/public trace сохраняются и покрыты отдельной регрессией.

`TaskingCase.resume_after_calls` запускает эту процедуру внутри benchmark после
указанного числа вызовов, если эпизод ещё не завершён. Prefix сохраняется рядом
с bundle; result указывает время, calls, prefix digest и schedule cursor.
Это **in-process cold replay**, не квалификация restart в отдельном OS process.
Benchmark удерживает cursor своего статического контроллера; arbitrary callback
state не умеет восстанавливать, поэтому callback + resume отвергаются заранее.
Если эпизод закончился раньше requested boundary, `resume` остаётся null;
такой запуск не доказывает покрытие продолжения.

## Матрица и измеренные исходы

```bash
python -m examples.modeling.tasking_schedule_study --output /tmp/tasking-schedule
python -m pytest -q tests/test_tasking_schedule.py tests/test_tasking_benchmark.py
```

Четыре cases × две политики: одна доступная камера, две доступные камеры,
две камеры с отказом станции, две камеры с продолжением после третьего вызова.
Во всех cases одна и та же явно synthetic базовая группировка; орбита второго
аппарата заранее немного повёрнута, hardware camera profile задан вызывающей
стороной. Runtime не создаёт или перемещает аппараты для достижения целей.
Это close-formation fixture, не доказательство safety formation или модели
произвольной промышленной группировки. Ground terminal и native RF остаются общими.

У каждой политики: одна камера доставила 1/2 заказов; две камеры — 2/2;
отказ станции — 0/2. У fixed-plan при отказе одно rejected joint action;
native replay при этом корректен, а положительный SFT не создаётся.
Это различие policy quality, business outcome и integrity, а не успешная
доставка при отказе. Вторая камера и её CPU/энергия оплачиваются native ресурсами.

Prefix на t=3 содержит две работающие CPU-задачи с `remaining_sec=1.0`.
После продолжения сохранились продукты, их владельцы, progress и ledgers.
Для reactive и fixed-plan **полные canonical episode records** direct/continued
совпали, включая messages, все actions/observations и terminal state.

Такие пары — контролируемые дубликаты, не независимые train/test samples.
Для обучения их следует дедуплицировать по episode hash и разделять splits
по исходным mission families; отдельная dataset release/C04 здесь не создана.
Суммарная stress completion fraction не оценивает рыночный SLA или прибыль.

## Что остаётся

Новые заявки и отмены уже имеют отдельные native/demand механизмы в проекте.
Для C01-B2 нужно расширить geographic compiler и его replay contract, связать
новые AOI/quality/custody lineage, goal и полный знаменатель внешних заказов.
Добавление произвольного `request_added` в готовый sealed case не является
корректной интеграцией. Этот подэтап сохранён в очереди.

Также открыты callback/model-state checkpoints, process-level orchestration
политик, независимые реальные сцены, C02 договорные tariffs и C04 LLM comparisons.
Не проводились real-customer pilot, LLM inference/training или flight calibration.
Исторические source-bound records требуют своего кода и не переписывались.

Артефакты: `artifacts/tasking-c01-b1-20261204/`: `study`, `final-tests.xml`,
`compact-tests.xml`, `installed-study`, `installed-smoke.json`. Старый `tests.xml`
содержит промежуточный прогон и не входит в итоговый счёт.

70 уникальных тестов прошли (42 основной regression + 28 compact transport).
Установленный wheel отдельно выполнил dual/fixed direct и continued cases:
2/2 доставки в обоих, с точным совпадением episode records и source parity
423 модулей. Receipt:
[`TASKING_SCHEDULE_C01_B1_V1.json`](acceptance/TASKING_SCHEDULE_C01_B1_V1.json).
